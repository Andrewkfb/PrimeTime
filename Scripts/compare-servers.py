#!/usr/bin/env python3
"""Side-by-side comparison of the Swift and Python PrimeTime servers (Python port, plan step 7).

Starts the Swift build and the Python server at the same moment against two copies of one seed database,
sends both the same requests and compares the answers:

  Phase A  reads: every GET route of the Swift router (parsed from Sources/PrimeTimeServer), static files,
           unknown routes and wrong methods, the tuner routes on the private Unix socket.
  Phase B  writes: the admin's mutations (channels, programming, groups, logos, renumbering, collections, rule
           previews, batch edits, setup calls, webhook, backup), then a table-by-table database comparison.
  Phase C  density: about 40 channels over the seed library, guide/XMLTV/lineup comparison, response times
           (median of 7 warm requests) and peak RSS of both processes.

Usage (from anywhere; standard library only):

    Scripts/compare-servers.py --swift-binary .build/debug/PrimeTimeServer \\
        --database /path/to/primetime.sqlite [--work-dir DIR] [--phases ABC] [--keep] [--verbose]

A release build (`swift build -c release`, then .build/release/PrimeTimeServer) runs the whole comparison in about
ten minutes and gives fairer Phase C timings; a debug build works but is several times slower.

Startup: each server extends every channel's playout to now + 7 days when it starts, so an off-air channel's last
airing ends at a second that depends on when that ran. The Swift server is started first and the Python start is
delayed (calibrated automatically, or --python-delay) until both stored playouts end at the same second. Paired
requests are then sent to both servers at once, early in a wall-clock second, so request-time `now` matches too.

Without --database both servers start empty. No Jellyfin is configured, so provider-backed routes answer with
their "not connected" errors, which are compared too. The work directory (a fresh temporary directory by default)
holds both config directories and server logs and is deleted at the end unless --keep is given.

Privacy: the seed database may be private. This script never prints row contents: request labels are templates
(`{movie}` rather than the id or title used), mismatches are reported as route + JSON path + kind of difference,
string values are never printed, and the work directory is removed when done.

Exit status: 0 when every difference is covered by a rule listed below, 1 otherwise, 2 on a setup failure.
"""
from __future__ import annotations

import argparse
import base64
import collections
import datetime as dt
import fnmatch
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parent.parent
TZ_NAME = "America/New_York"
HOST_HEADER = "primetime.compare:8090"  # Same Host for both, so XMLTV's base URL is identical.
WEBHOOK_SECRET = "compare-servers-webhook-secret"

# ----------------------------------------------------------------------------------------------------------------
# Every rule that lets a difference through. Each one is counted when it fires and listed in the summary.
# ----------------------------------------------------------------------------------------------------------------

# Applied to every string in both JSON bodies (and to text bodies) before comparing.
STRING_NORMALIZERS: list[tuple[str, str, str, str]] = [
    # (id, regex, replacement, reason)
    ("config-dir", r"<CONFIG_DIR>", "<config>",
     "Each server has its own config directory; /api/playout reports its database path."),
    ("uuid", r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "<uuid>",
     "Random UUIDs: uploaded artwork file names, batch IDs, publication markers."),
    ("logo-version", r"(/api/(?:channels|collections)/\d+/(?:logo|image))\?v=\d+", r"\1?v=<hash>",
     "An uploaded logo's ?v= is a hash of its random file name and the save time."),
]

# Differences at these JSON paths are ignored. (id, route regex on the request label, path glob, action, reason)
# action: "ignore", or "tolerance:N" for numbers that may differ by up to N.
IGNORE_RULES: list[tuple[str, str, str, str, str]] = [
    ("sqlite-version", r"^GET /health$", "sqliteVersion", "ignore",
     "Swift links its bundled SQLite amalgamation; Python uses the interpreter's SQLite library."),
    ("log-time", r"/api/system/logs", "entries[*].time", "ignore",
     "Wall-clock time an operation-log event was written (process start, requests)."),
    ("log-download-time", r"/api/system/logs/download", "[*].time", "ignore",
     "Wall-clock time an operation-log event was written."),
    ("horizon-seconds", r"/api/(system/status|channels/lineup)", "channels[*].*econds", "tolerance:2",
     "Seconds of scheduled playout left, computed from the clock at request time."),
    ("sync-run-times", r"/api/system/status", "*Sync.*At", "ignore",
     "Wall-clock start/finish of sync runs."),
    ("backup-created", r"/api/system/backup", "createdAt", "ignore", "Wall-clock time the backup was made."),
    ("backup-artwork-crc", r"/api/system/backup", "files[*].crc32", "ignore",
     "The database file inside a backup differs in wall-clock columns; its contents are compared table by table."),
    ("backup-artwork-bytes", r"/api/system/backup", "files[*].bytes", "ignore",
     "SQLite page layout of the snapshot differs between SQLite builds; contents are compared table by table."),
]

# Known, explained differences between the servers (SWIFT-PARITY notes or nondeterministic Swift behavior).
ACCEPTED_DIFFERENCES: list[tuple[str, str, str, str, str]] = [
    # (id, route regex, path glob, action, reason) -- same format as IGNORE_RULES.
    # Also accepted, counted separately in the summary: JSON responses that differ only in object key order (Swift
    # encodes keyed containers in per-process hash order; clients never rely on key order), and stored JSON columns
    # in DB_UNORDERED_JSON_COLUMNS, compared after parsing for the same reason.
    ("swift-trap-500", r"^$", "", "ignore",
     "SWIFT-PARITY (rules/rule_routes.py): a negative rule-preview limit traps Swift's prefix(_:) and stops the "
     "server; Python answers 500. Sent to Python only, so the Swift server keeps running."),
]

# Response headers never compared: per-connection or per-moment values.
IGNORED_HEADERS = {"date", "server", "connection", "keep-alive", "transfer-encoding"}

# Database columns that hold wall-clock timestamps (excluded from the table comparison).
DB_TIMESTAMP_COLUMNS: dict[str, set[str]] = {
    "channels": {"created_at", "updated_at"},
    "collections": {"created_at", "updated_at"},
    "schema_migrations": {"applied_at"},
    "sync_runs": {"started_at", "finished_at"},
    "metadata_batches": {"created_at"},
    "retired_rule_results": {"captured_at"},
    "collection_publications": {"last_published"},
    "items": {"synced_at"},
}
# Columns holding random UUIDs: compared after the "uuid" normalizer.
DB_UUID_COLUMNS: dict[str, set[str]] = {
    "channels": {"logo_file"},
    "collections": {"image_file"},
    "metadata_batches": {"id"},
    "metadata_undo": {"batch_id"},
    "collection_publications": {"marker"},
}
# Text columns Swift writes with a plain JSONEncoder (no .sortedKeys): Swift emits object keys in per-process hash
# order, Python in declaration order. Compared after parsing; an accepted difference ("stored-json-key-order").
DB_UNORDERED_JSON_COLUMNS: dict[str, set[str]] = {
    "channels": {"programming"},
    "metadata_undo": {"before_json", "after_json"},
    "sync_runs": {"summary"},
}
# settings rows whose value is a wall-clock timestamp.
DB_TIMESTAMP_SETTINGS = {"lastNightly"}

SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
JSON_TOKEN = re.compile(rb'"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null')


# ----------------------------------------------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------------------------------------------

class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


@dataclass
class Resp:
    status: int
    headers: list[tuple[str, str]]
    body: bytes
    elapsed: float
    error: str | None = None

    def header(self, name: str) -> str | None:
        for key, value in self.headers:
            if key.lower() == name.lower():
                return value
        return None

    def json(self) -> Any:
        return json.loads(self.body)


def http_request(server: "Server", method: str, path: str, body: bytes | None = None,
                 headers: dict[str, str] | None = None, unix: bool = False, timeout: float = 300) -> Resp:
    started = time.perf_counter()
    try:
        if unix:
            conn: http.client.HTTPConnection = UnixHTTPConnection(server.socket_path, timeout)
        else:
            conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=timeout)
        all_headers = {"Host": HOST_HEADER, "Accept": "application/json", "Connection": "close"}
        all_headers.update(headers or {})
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for key, value in all_headers.items():
            conn.putheader(key, value)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        response = conn.getresponse()
        data = response.read()
        result = Resp(response.status, response.getheaders(), data, time.perf_counter() - started)
        conn.close()
        return result
    except (OSError, http.client.HTTPException) as error:
        return Resp(0, [], b"", time.perf_counter() - started, error=type(error).__name__)


# ----------------------------------------------------------------------------------------------------------------
# Servers
# ----------------------------------------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    def __init__(self, name: str, command: list[str], work: Path, extra_env: dict[str, str]):
        self.name = name
        self.command = command
        self.config_dir = work / f"config-{name}"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.socket_path = f"/tmp/ptc-{os.getpid()}-{name}.sock"
        self.log_path = work / f"{name}.log"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("JELLYFIN_", "PRIMETIME_", "FANART_"))}
        env.update({
            "TZ": TZ_NAME, "PRIMETIME_CONFIG_DIR": str(self.config_dir), "PRIMETIME_PORT": str(self.port),
            "PRIMETIME_HOST": "127.0.0.1", "PRIMETIME_TUNER_SOCKET": self.socket_path,
            "PRIMETIME_PUBLIC_DIR": "Public", "PRIMETIME_WEBHOOK_SECRET": WEBHOOK_SECRET,
        })
        env.update(extra_env)
        self.env = env
        self.process: subprocess.Popen | None = None
        self.peak_rss: dict[str, int] = collections.defaultdict(int)

    @property
    def database(self) -> Path:
        return self.config_dir / "primetime.sqlite"

    def start(self) -> None:
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)
        log = open(self.log_path, "wb")
        self.process = subprocess.Popen(self.command, cwd=REPO, env=self.env, stdout=log, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
        log.close()

    def wait_ready(self, timeout: float = 90) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.process and self.process.poll() is not None:
                raise SystemExit(f"{self.name} server exited with status {self.process.returncode}; see {self.log_path}")
            response = http_request(self, "GET", "/health", timeout=2)
            if response.status == 200 and os.path.exists(self.socket_path):
                return
            time.sleep(0.1)
        raise SystemExit(f"{self.name} server did not become ready; see {self.log_path}")

    def rss_kb(self) -> int:
        if not self.process or self.process.poll() is not None:
            return 0
        try:
            out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.process.pid)], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
            return int(out or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0

    def prepare(self) -> None:
        """Values every phase uses: guide windows from the last half hour, and a filler folder the server lists."""
        now = int(time.time())
        half = now - now % 1800
        self.ids["t0"] = (half, half)
        self.ids["t0iso"] = (dt.datetime.fromtimestamp(half, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),) * 2
        self.ids["t3h"] = (half + 3 * 3600,) * 2
        self.ids["t1d"] = (half + 86400,) * 2
        self.ids["t8d"] = (half + 8 * 86400,) * 2
        folders = self.swift_json("/api/library/filler-folders") or {"folders": []}
        candidates = [f for f in self.fx.values.get("folder_candidates", []) if f in folders["folders"]]
        self.fx.values["folder"] = (candidates or folders["folders"] or [""])[0]

    def stop(self) -> None:
        if not self.process or self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=10)
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)


class RSSSampler(threading.Thread):
    def __init__(self, servers: list[Server]):
        super().__init__(daemon=True)
        self.servers = servers
        self.phase = "A"
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.is_set():
            for server in self.servers:
                rss = server.rss_kb()
                server.peak_rss[self.phase] = max(server.peak_rss[self.phase], rss)
                server.peak_rss["overall"] = max(server.peak_rss["overall"], rss)
            self.stop_event.wait(0.2)


# ----------------------------------------------------------------------------------------------------------------
# Comparison
# ----------------------------------------------------------------------------------------------------------------

def glob_to_regex(glob: str) -> re.Pattern:
    out = ""
    i = 0
    while i < len(glob):
        if glob.startswith("[*]", i):
            out += r"\[\d+\]"
            i += 3
        elif glob[i] == "*":
            out += r"[^.\[]*"
            i += 1
        else:
            out += re.escape(glob[i])
            i += 1
    return re.compile("^" + out + "$")


@dataclass(eq=False)
class Rule:
    id: str
    route: re.Pattern
    path: re.Pattern
    action: str
    reason: str
    category: str
    fired: int = 0


def build_rules() -> list[Rule]:
    rules = []
    for category, table in (("ignore", IGNORE_RULES), ("accepted", ACCEPTED_DIFFERENCES)):
        for rule_id, route, path, action, reason in table:
            rules.append(Rule(rule_id, re.compile(route), glob_to_regex(path), action, reason, category))
    return rules


def fmt_key(key: str) -> str:
    return key if SAFE_KEY.match(key) else "<key>"


def json_diff(a: Any, b: Any, path: str = "", out: list | None = None) -> list[tuple[str, str, Any, Any]]:
    """(path, kind, swift, python) for each difference. Values are kept for tolerance rules, never printed
    unless they are numbers."""
    if out is None:
        out = []
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        if type(a) is not type(b) or a != b:
            out.append((path, "value" if type(a) is type(b) else "type", a, b))
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for key in a.keys() | b.keys():
            sub = f"{path}.{fmt_key(key)}" if path else fmt_key(key)
            if key not in b:
                out.append((sub, "missing in python", a[key], None))
            elif key not in a:
                out.append((sub, "extra in python", None, b[key]))
            else:
                json_diff(a[key], b[key], sub, out)
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append((path, f"length {len(a)} vs {len(b)}", len(a), len(b)))
        for index, (x, y) in enumerate(zip(a, b)):
            json_diff(x, y, f"{path}[{index}]", out)
        return out
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if type(a) is not type(b):
            out.append((path, f"number format ({type(a).__name__} vs {type(b).__name__})", a, b))
        elif a != b:
            out.append((path, "value", a, b))
        return out
    if type(a) is not type(b):
        out.append((path, f"type ({type(a).__name__} vs {type(b).__name__})", a, b))
    elif a != b:
        out.append((path, "value", a, b))
    return out


def describe(kind: str, a: Any, b: Any) -> str:
    if kind == "value" and isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return f"value {a} vs {b}"
    if kind == "value" and isinstance(a, str) and isinstance(b, str):
        first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        return f"string differs (length {len(a)} vs {len(b)}, first difference at {first})"
    return kind


class Comparator:
    def __init__(self, servers: tuple[Server, Server], verbose: bool):
        self.swift, self.python = servers
        self.verbose = verbose
        self.rules = build_rules()
        self.normalizer_fired: collections.Counter = collections.Counter()
        self.stats: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        self.mismatches: list[tuple[str, str, list[str]]] = []
        self.phase = "A"
        self.requested_paths: list[tuple[str, str, bool]] = []  # (method, path, unix)

    # Normalization ------------------------------------------------------------------------------------------

    def normalizers(self, side: Server) -> list[tuple[str, re.Pattern, str]]:
        result = []
        for rule_id, pattern, replacement, _ in STRING_NORMALIZERS:
            if pattern == "<CONFIG_DIR>":
                pattern = re.escape(str(side.config_dir))
            result.append((rule_id, re.compile(pattern), replacement))
        return result

    def normalize(self, value: Any, side: Server, fired: set[str]) -> Any:
        if isinstance(value, str):
            for rule_id, pattern, replacement in self.normalizers(side):
                new = pattern.sub(replacement, value)
                if new != value:
                    fired.add(rule_id)
                    value = new
            return value
        if isinstance(value, list):
            return [self.normalize(v, side, fired) for v in value]
        if isinstance(value, dict):
            return {k: self.normalize(v, side, fired) for k, v in value.items()}
        return value

    def normalize_bytes(self, body: bytes, side: Server, fired: set[str]) -> bytes:
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return body
        normalized = self.normalize(text, side, fired)
        return normalized.encode("utf-8")

    def rule_for(self, label: str, path: str, a: Any, b: Any) -> Rule | None:
        for rule in self.rules:
            if not rule.route.search(label) or not rule.path.match(path):
                continue
            if rule.action == "ignore":
                return rule
            if rule.action.startswith("tolerance:"):
                limit = float(rule.action.split(":", 1)[1])
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(a - b) <= limit:
                    return rule
        return None

    # Comparison ---------------------------------------------------------------------------------------------

    def compare(self, label: str, rs: Resp, rp: Resp, mode: str = "auto") -> bool:
        problems: list[str] = []
        fired_norm: set[str] = set()
        fired_rules: list[Rule] = []
        if rs.error or rp.error:
            problems.append(f"transport error swift={rs.error} python={rp.error}")
        if rs.status != rp.status:
            problems.append(f"status {rs.status} vs {rp.status}")
        # Headers.
        hs = {k.lower(): v for k, v in rs.headers if k.lower() not in IGNORED_HEADERS}
        hp = {k.lower(): v for k, v in rp.headers if k.lower() not in IGNORED_HEADERS}
        is_head = label.startswith("HEAD ")
        for name in sorted(hs.keys() | hp.keys()):
            if name == "content-length" and not is_head:
                continue
            vs, vp = hs.get(name), hp.get(name)
            if vs is not None and vp is not None:
                vs = self.normalize(vs, self.swift, fired_norm)
                vp = self.normalize(vp, self.python, fired_norm)
            if vs != vp:
                problems.append(f"header {name}: " + ("missing in python" if vp is None else
                                                      "extra in python" if vs is None else "differs"))
        # Body.
        content_type = (hs.get("content-type") or "").split(";")[0].strip()
        if mode == "auto":
            mode = "json" if content_type == "application/json" and rs.body and rp.body else \
                "ndjson" if content_type == "application/x-ndjson" else "bytes"
        exact = rs.body == rp.body
        if mode in ("json", "backup") and not exact:
            try:
                js, jp = json.loads(rs.body), json.loads(rp.body)
            except ValueError:
                problems.append("body is not JSON on one side")
            else:
                if mode == "backup":
                    problems += self.compare_backup(js, jp, fired_norm)
                js = self.normalize(js, self.swift, fired_norm)
                jp = self.normalize(jp, self.python, fired_norm)
                if mode == "backup":
                    for archive in (js, jp):
                        for file in archive.get("files", []):
                            file.pop("data", None)
                diffs = json_diff(js, jp)
                for path, kind, a, b in diffs:
                    rule = self.rule_for(label, path, a, b)
                    if rule:
                        fired_rules.append(rule)
                    else:
                        problems.append(f"{path or '<root>'}: {describe(kind, a, b)}")
                if not diffs and not fired_norm and not fired_rules:
                    # Parsed bodies match: only key order or token spelling can differ.
                    ts = collections.Counter(JSON_TOKEN.findall(rs.body))
                    tp = collections.Counter(JSON_TOKEN.findall(rp.body))
                    if ts != tp:
                        problems.append("raw JSON spelling differs (escaping or number format)")
                    else:
                        self.stats[self.phase]["key order only"] += 1
        elif mode == "ndjson" and not exact:
            try:
                ls = [json.loads(line) for line in rs.body.splitlines() if line.strip()]
                lp = [json.loads(line) for line in rp.body.splitlines() if line.strip()]
            except ValueError:
                problems.append("body is not JSON lines on one side")
            else:
                for path, kind, a, b in json_diff(ls, lp):
                    rule = self.rule_for(label, path, a, b)
                    if rule:
                        fired_rules.append(rule)
                    else:
                        problems.append(f"{path or '<root>'}: {describe(kind, a, b)}")
        elif mode == "bytes" and not exact:
            ns = self.normalize_bytes(rs.body, self.swift, fired_norm)
            np_ = self.normalize_bytes(rp.body, self.python, fired_norm)
            if ns != np_:
                first = next((i for i, (x, y) in enumerate(zip(ns, np_)) if x != y), min(len(ns), len(np_)))
                problems.append(f"body bytes differ (length {len(rs.body)} vs {len(rp.body)}, first difference at {first})")
        # Bookkeeping.
        stats = self.stats[self.phase]
        stats["compared"] += 1
        if problems:
            stats["mismatched"] += 1
            self.mismatches.append((self.phase, label, problems))
            print(f"  MISMATCH [{self.phase}] {label}")
            for problem in problems[:25]:
                print(f"      {problem}")
            if len(problems) > 25:
                print(f"      ... {len(problems) - 25} more")
        else:
            if exact and rs.status == rp.status:
                stats["identical"] += 1
            else:
                stats["matched after rules"] += 1
            for rule_id in fired_norm:
                self.normalizer_fired[rule_id] += 1
            for rule in set(fired_rules):
                rule.fired += 1
            if self.verbose:
                print(f"  ok [{self.phase}] {rs.status} {label}")
        return not problems

    def compare_backup(self, js: dict, jp: dict, fired: set[str]) -> list[str]:
        """The database inside each backup is compared table by table; artwork byte for byte."""
        problems = []
        files_s = {self.normalize(f.get("path", ""), self.swift, fired): f for f in js.get("files", [])}
        files_p = {self.normalize(f.get("path", ""), self.python, fired): f for f in jp.get("files", [])}
        if sorted(files_s) != sorted(files_p):
            problems.append("backup file list differs")
        with tempfile.TemporaryDirectory(dir=self.swift.config_dir.parent) as tmp:
            for path in files_s.keys() & files_p.keys():
                ds = base64.b64decode(files_s[path].get("data", ""))
                dp = base64.b64decode(files_p[path].get("data", ""))
                if path == "primetime.sqlite":
                    (Path(tmp) / "s.sqlite").write_bytes(ds)
                    (Path(tmp) / "p.sqlite").write_bytes(dp)
                    for problem in compare_databases(Path(tmp) / "s.sqlite", Path(tmp) / "p.sqlite"):
                        problems.append(f"backup database: {problem}")
                elif ds != dp:
                    problems.append(f"backup artwork {path} differs")
        return problems

    def summary_ok(self) -> bool:
        return not self.mismatches


# ----------------------------------------------------------------------------------------------------------------
# Database comparison
# ----------------------------------------------------------------------------------------------------------------

UUID_RE = re.compile(STRING_NORMALIZERS[1][1])
ORDER_ONLY = [0]  # Stored JSON values compared after parsing (DB_UNORDERED_JSON_COLUMNS).


def sort_key(row: tuple) -> tuple:
    return tuple((0, 0) if v is None else (1, v) if isinstance(v, (int, float)) else (2, v) if isinstance(v, str)
                 else (3, bytes(v)) for v in row)


def compare_databases(path_s: Path, path_p: Path) -> list[str]:
    problems: list[str] = []
    cs, cp = sqlite3.connect(str(path_s)), sqlite3.connect(str(path_p))
    try:
        schema_s = set(cs.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        schema_p = set(cp.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        for kind, name, _ in sorted(schema_s ^ schema_p, key=lambda r: (r[0], r[1], r[2] or "")):
            problems.append(f"schema object {kind} {name} differs")
        tables = sorted(n for (n,) in cs.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
        for table in tables:
            info = cs.execute(f'PRAGMA table_info("{table}")').fetchall()
            columns = [r[1] for r in info if r[1] not in DB_TIMESTAMP_COLUMNS.get(table, set())]
            pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5] > 0]
            uuid_cols = DB_UUID_COLUMNS.get(table, set())
            select = f'SELECT {", ".join(chr(34) + c + chr(34) for c in columns)} FROM "{table}"'
            try:
                rows_s, rows_p = cs.execute(select).fetchall(), cp.execute(select).fetchall()
            except sqlite3.Error as error:
                problems.append(f"{table}: cannot read ({error.__class__.__name__})")
                continue

            def clean(row: tuple) -> tuple:
                values = list(row)
                for index, column in enumerate(columns):
                    if column in DB_UNORDERED_JSON_COLUMNS.get(table, set()) and isinstance(values[index], str):
                        try:
                            parsed = json.dumps(json.loads(values[index]), sort_keys=True)
                        except ValueError:
                            parsed = None
                        if parsed is not None and parsed != values[index]:
                            values[index] = parsed
                            ORDER_ONLY[0] += 1
                    if column in uuid_cols and isinstance(values[index], str):
                        values[index] = UUID_RE.sub("<uuid>", values[index])
                    if table == "settings" and column == "value" and row[columns.index("key")] in DB_TIMESTAMP_SETTINGS:
                        values[index] = "<time>"
                return tuple((type(v).__name__, v) for v in values)

            clean_s = sorted((clean(r) for r in rows_s), key=repr)
            clean_p = sorted((clean(r) for r in rows_p), key=repr)
            if clean_s == clean_p:
                continue
            detail = f"{table}: {len(rows_s)} vs {len(rows_p)} rows"
            key_cols = [c for c in pk if c in columns and c not in uuid_cols]
            if key_cols:
                index = [columns.index(c) for c in key_cols]
                by_s = {tuple(r[i] for i in index): r for r in clean_s}
                by_p = {tuple(r[i] for i in index): r for r in clean_p}
                only_s, only_p = len(by_s.keys() - by_p.keys()), len(by_p.keys() - by_s.keys())
                differing = collections.Counter()
                deltas: dict[str, set] = collections.defaultdict(set)
                for key in by_s.keys() & by_p.keys():
                    for i, column in enumerate(columns):
                        if by_s[key][i] != by_p[key][i]:
                            differing[column] += 1
                            a, b = by_s[key][i][1], by_p[key][i][1]
                            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and len(deltas[column]) < 5:
                                deltas[column].add(b - a)
                cols = ", ".join(f"{c} x{n}" + (f" (python-swift deltas {sorted(deltas[c])})" if deltas[c] else "")
                                 for c, n in differing.most_common())
                detail += f"; only in swift {only_s}, only in python {only_p}; differing columns: {cols or 'none'}"
            else:
                ms, mp = collections.Counter(clean_s), collections.Counter(clean_p)
                detail += f"; {sum((ms - mp).values())} rows only in swift, {sum((mp - ms).values())} only in python"
            problems.append(detail)
    finally:
        cs.close()
        cp.close()
    return problems


# ----------------------------------------------------------------------------------------------------------------
# The run
# ----------------------------------------------------------------------------------------------------------------

def swift_routes() -> list[tuple[str, str, str]]:
    """(method, path pattern, listener) for every route of the Swift routers; listener is http or unix."""
    routes = []
    pattern = re.compile(r'\b(api|router)\.(get|post|put|patch|delete|head)\("([^"]+)"')
    for source in sorted((REPO / "Sources/PrimeTimeServer").rglob("*.swift")):
        text = source.read_text()
        for prefix, method, path in pattern.findall(text):
            if source.name == "TunerRoutes.swift":
                routes.append((method.upper(), "/" + path.lstrip("/"), "unix"))
            elif prefix == "api":
                routes.append((method.upper(), "/api/" + path.lstrip("/"), "http"))
            else:
                routes.append((method.upper(), "/" + path.lstrip("/"), "http"))
    return routes


def route_regex(pattern: str) -> re.Pattern:
    return re.compile("^" + re.sub(r":[A-Za-z]+", r"[^/]+", re.escape(pattern).replace(r"\:", ":")) + "$")


def tiny_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes([200, 30, 30] * 4) for _ in range(4))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def slot(slot_id: str, **fields: Any) -> dict:
    """A ProgramSlot with every key (Swift's synthesized Codable requires them all)."""
    value = {"id": slot_id, "order": "custom", "skipIfLate": False, "amount": "untilNext", "count": 1, "minutes": 60,
             "tail": "next", "trim": False, "discardAttempts": 0, "rotation": "mix", "guide": "each", "title": "",
             "filler": "channel"}
    value.update(fields)
    return value


def template(template_id: str, name: str, **fields: Any) -> dict:
    value = {"id": template_id, "name": name, "match": "everyDay", "days": [], "dateStart": "12-01",
             "dateEnd": "12-24", "slots": [slot("s")]}
    value.update(fields)
    return value


def filler_settings(**fields: Any) -> dict:
    value = {"amount": "clips", "clips": 1, "minutes": 2, "placement": "after", "order": "shuffle", "padding": "off",
             "trim": True}
    value.update(fields)
    return value


TINY_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'


class Fixtures:
    """Real ids and values picked from the seed database. Used only inside requests, never printed."""

    def __init__(self, database: Path | None):
        self.values: dict[str, Any] = {}
        self.series: list[int] = []
        self.movies: list[int] = []
        self.videos: list[int] = []
        self.video_groups: list[int] = []
        self.genres: list[str] = []
        self.channels: list[tuple[int, int]] = []
        if database is None:
            self.libraries = []
            self.genres = ["Comedy", "Drama"]
            self.values.update(movie=1, movie2=2, series=1, series2=2, episode=1, video=1, group=1, season=1,
                               missing=1, term="the", term2="an", genre="Comedy", genre2="Drama", channel_id=1,
                               channel_number=1, folder_candidates=[])
            return
        db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        q = lambda sql, *a: db.execute(sql, a).fetchall()  # noqa: E731
        playable = "missing = 0 AND runtime_ticks > 0"
        self.movies = [r[0] for r in q(f"SELECT id FROM items WHERE kind='movie' AND {playable} ORDER BY id LIMIT 40")]
        self.series = [r[0] for r in q(f"""SELECT series_id FROM items WHERE kind='episode' AND {playable}
                                            AND series_id IS NOT NULL GROUP BY series_id ORDER BY COUNT(*) DESC, series_id LIMIT 40""")]
        self.videos = [r[0] for r in q(f"SELECT id FROM items WHERE kind='video' AND {playable} ORDER BY id LIMIT 20")]
        self.video_groups = [r[0] for r in q("""SELECT group_id FROM video_group_members m JOIN items i ON i.id = m.item_id
                                               WHERE i.missing = 0 AND i.runtime_ticks > 0 GROUP BY group_id
                                               ORDER BY COUNT(*) DESC, group_id LIMIT 12""")]
        genres: collections.Counter = collections.Counter()
        words: collections.Counter = collections.Counter()
        for genres_json, title in q("SELECT genres, title FROM items WHERE kind IN ('movie','series')"):
            try:
                genres.update(json.loads(genres_json or "[]"))
            except ValueError:
                pass
            words.update(w.lower() for w in re.findall(r"[A-Za-z]{4,}", title or ""))
        self.genres = [g for g, _ in genres.most_common(6)] or ["Comedy"]
        episode = q(f"SELECT id, season_id FROM items WHERE kind='episode' AND {playable} ORDER BY id LIMIT 1")
        missing = q("SELECT id FROM items WHERE missing = 1 ORDER BY id LIMIT 1")
        self.channels = [(r[0], r[1]) for r in q("SELECT id, number FROM channels ORDER BY number")]
        self.libraries = [r[0] for r in q("SELECT id FROM libraries ORDER BY id")]
        self.values.update(
            movie=(self.movies or [1])[0], movie2=(self.movies or [1, 2])[min(1, len(self.movies) - 1)],
            series=(self.series or [1])[0], series2=(self.series or [1, 1])[min(1, len(self.series) - 1)],
            episode=episode[0][0] if episode else 1, season=episode[0][1] if episode else 1,
            video=(self.videos or [1])[0], group=(self.video_groups or [1])[0],
            missing=missing[0][0] if missing else 999999,
            term=(words.most_common(1) or [("the", 0)])[0][0], term2=(words.most_common(5) or [("", 0)])[-1][0][:3],
            genre=self.genres[0], genre2=self.genres[min(1, len(self.genres) - 1)],
            channel_id=self.channels[0][0] if self.channels else 999999,
            channel_number=self.channels[0][1] if self.channels else 999,
        )
        # A filler folder that holds playable videos.
        directory = collections.Counter(os.path.dirname(p) for (p,) in q(
            f"SELECT path FROM items WHERE kind='video' AND {playable} AND path IS NOT NULL"))
        self.values["folder_candidates"] = [d for d, _ in directory.most_common(5)]
        db.close()


class Run:
    def __init__(self, args: argparse.Namespace, work: Path):
        self.args = args
        self.work = work
        python_cmd = shlex.split(args.python_cmd) if args.python_cmd else [sys.executable, "-m", "primetime"]
        self.swift = Server("swift", [str(Path(args.swift_binary).resolve())], work, {})
        self.python = Server("python", python_cmd, work, {"PYTHONPATH": str(REPO / "Sources")})
        self.servers = [self.swift, self.python]
        self.cmp = Comparator((self.swift, self.python), args.verbose)
        self.fx = Fixtures(Path(args.database) if args.database else None)
        self.ids: dict[str, tuple[Any, Any]] = {}
        self.timings: list[tuple[str, float, float]] = []
        self.db_results: list[tuple[str, list[str]]] = []
        self.sampler = RSSSampler(self.servers)
        self.started_at = 0.0

    # Plumbing -----------------------------------------------------------------------------------------------

    def value(self, name: str, side: int) -> Any:
        if name in self.ids:
            return self.ids[name][side]
        return self.fx.values[name]

    def fill(self, template: str, side: int) -> str:
        def value(match: re.Match) -> str:
            text = str(self.value(match.group(1), side))
            return text if match.group(1) == "tsrc" else urllib.parse.quote(text, safe="")
        return re.sub(r"\{(\w+)\}", value, template)

    def fill_body(self, body: Any, side: int) -> Any:
        if callable(body):
            return body(lambda name: self.value(name, side))
        return body

    @staticmethod
    def align() -> None:
        """Start paired requests early in a wall-clock second, so both servers read the same `now`."""
        fraction = time.time() % 1
        if fraction > 0.45:
            time.sleep(1.02 - fraction)

    def req(self, method: str, template: str, body: Any = None, headers: dict[str, str] | None = None,
            raw: bytes | None = None, mode: str = "auto", unix: bool = False, label: str | None = None,
            save: str | None = None, save_key: str = "id") -> tuple[Resp, Resp]:
        """Sends the same request to both servers at once and compares the answers. `template` may name values
        as {name}; the label shows the template, never the values."""
        label = label or f"{method} {template}"
        prepared = []
        for side in (0, 1):
            path = self.fill(template, side)
            data = raw
            hdrs = dict(headers or {})
            if body is not None:
                data = json.dumps(self.fill_body(body, side)).encode()
                hdrs.setdefault("Content-Type", "application/json")
            prepared.append((path, data, hdrs))
            self.cmp.requested_paths.append((method, path.split("?")[0], unix))
        results: list[Resp | None] = [None, None]

        def send(side: int) -> None:
            path, data, hdrs = prepared[side]
            results[side] = http_request(self.servers[side], method, path, data, hdrs, unix=unix)

        self.align()
        threads = [threading.Thread(target=send, args=(i,)) for i in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        rs, rp = results
        assert rs is not None and rp is not None
        if max(rs.elapsed, rp.elapsed) > self.args.slow:
            print(f"  slow [{self.cmp.phase}] {label}: swift {rs.elapsed:.1f} s, python {rp.elapsed:.1f} s")
        self.cmp.compare(label, rs, rp, mode)
        if save:
            pair = []
            for response in (rs, rp):
                try:
                    data = response.json()
                    for part in save_key.split("."):
                        data = data[part]
                    pair.append(data)
                except (ValueError, KeyError, TypeError, IndexError):
                    pair.append(None)
            self.ids[save] = (pair[0], pair[1])
        return rs, rp

    def python_only(self, method: str, template: str, body: Any, label: str, expect_status: int, rule_id: str) -> None:
        """For a request that stops the Swift server (a trap): only Python is asked, and it must answer
        `expect_status`. Counted under the named accepted difference."""
        response = http_request(self.python, method, self.fill(template, 1), json.dumps(body).encode(),
                                {"Content-Type": "application/json"})
        stats = self.cmp.stats[self.cmp.phase]
        stats["compared"] += 1
        if response.status == expect_status:
            stats["matched after rules"] += 1
            next(r for r in self.cmp.rules if r.id == rule_id).fired += 1
        else:
            stats["mismatched"] += 1
            self.cmp.mismatches.append((self.cmp.phase, label, [f"python status {response.status}, expected {expect_status}"]))
            print(f"  MISMATCH [{self.cmp.phase}] {label}: python status {response.status}, expected {expect_status}")

    def get(self, template: str, **kw: Any) -> tuple[Resp, Resp]:
        return self.req("GET", template, **kw)

    def swift_json(self, path: str) -> Any:
        response = http_request(self.swift, "GET", path)
        return response.json() if response.status == 200 else None

    # Lifecycle ----------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Starts both servers so that their startup playout catch-up reads the same clock second.

        The catch-up extends every channel to now + 7 days, so an off-air channel's last airing ends at a time that
        depends on the second the catch-up ran. The two servers take different times to get there (a Swift debug
        build needs a few seconds), so the Python start is delayed by the measured difference and the pair is
        restarted on fresh copies until the stored playout ends agree."""
        delay = self.args.python_delay
        low: float | None = None
        high: float | None = None
        for attempt in range(8):
            for server in self.servers:
                for suffix in ("", "-wal", "-shm"):
                    Path(str(server.database) + suffix).unlink(missing_ok=True)
                if self.args.database:
                    shutil.copy2(self.args.database, server.database)
            self.align()
            self.started_at = time.time()
            self.swift.start()
            if delay > 0:
                time.sleep(delay)
            self.python.start()
            for server in self.servers:
                server.wait_ready()
            time.sleep(1.5)  # Let both finish the startup playout catch-up.
            ends = []
            for server in self.servers:
                db = sqlite3.connect(str(server.database))
                ends.append(dict(db.execute("SELECT channel_id, MAX(end) FROM airings GROUP BY channel_id").fetchall()))
                db.close()
            deltas = {ends[0][c] - ends[1].get(c, ends[0][c]) for c in ends[0]}
            if deltas <= {0}:
                break
            shift = max(deltas, key=abs)
            print(f"  startup catch-up differs by {shift} s (python delay {delay:.2f} s); restarting both")
            for server in self.servers:
                server.stop()
            # The first correction is the whole difference; after that, halve the step whenever it overshoots.
            # Bisect between the largest delay that started Python too early and the smallest that was too late.
            if shift > 0:
                low = delay if low is None else max(low, delay)
            else:
                high = delay if high is None else min(high, delay)
            delay = (low + high) / 2 if low is not None and high is not None else max(0.0, delay + shift)
        else:
            raise SystemExit("Could not start both servers with the same startup playout; try --python-delay.")
        for server in self.servers:
            server.peak_rss["idle"] = server.rss_kb()
        self.sampler.start()

    def prepare(self) -> None:
        """Values every phase uses: guide windows from the last half hour, and a filler folder the server lists."""
        now = int(time.time())
        half = now - now % 1800
        self.ids["t0"] = (half, half)
        self.ids["t0iso"] = (dt.datetime.fromtimestamp(half, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),) * 2
        self.ids["t3h"] = (half + 3 * 3600,) * 2
        self.ids["t1d"] = (half + 86400,) * 2
        self.ids["t8d"] = (half + 8 * 86400,) * 2
        folders = self.swift_json("/api/library/filler-folders") or {"folders": []}
        candidates = [f for f in self.fx.values.get("folder_candidates", []) if f in folders["folders"]]
        self.fx.values["folder"] = (candidates or folders["folders"] or [""])[0]

    def stop(self) -> None:
        self.sampler.stop_event.set()
        for server in self.servers:
            server.stop()

    # Phase A --------------------------------------------------------------------------------------------------

    def phase_a(self) -> None:
        print("Phase A: reads")
        self.cmp.phase = self.sampler.phase = "A"
        fx = self.fx

        # Health, root, static files.
        self.get("/health")
        self.req("HEAD", "/health")
        self.get("/")
        self.get("/index.html")
        self.req("HEAD", "/")
        assets = ["/styles.css", "/src/api.js", "/src/main.js", "/favicon.png", "/apple-touch-icon.png", "/channels-ui.css"]
        for asset in assets:
            rs, _ = self.get(asset)
            etag = rs.header("etag")
            if etag:
                self.get(asset, headers={"If-None-Match": etag}, label=f"GET {asset} If-None-Match")
                self.get(asset, headers={"If-None-Match": '"other"'}, label=f"GET {asset} If-None-Match other")
        for spec in ("bytes=0-99", "bytes=100-", "bytes=-50", "bytes=5-5", "bytes=99999999-", "bytes=abc", "bytes=0-1,4-6", "bytes=50-10"):
            self.get("/src/api.js", headers={"Range": spec}, label=f"GET /src/api.js Range {spec}")
        self.req("HEAD", "/src/api.js", headers={"Range": "bytes=0-9"}, label="HEAD /src/api.js Range")
        self.get("/src/", label="GET /src/ (directory)")
        self.get("/src/nope.js")
        self.get("/../Package.swift", label="GET /../Package.swift (traversal)")
        self.get("/%2e%2e/Package.swift", label="GET /%2e%2e/Package.swift (traversal)")

        # Unknown routes and wrong methods.
        for path in ("/nope", "/api/nope", "/api/channels/abc", "/api/channels/1/nope", "/api/library/items/abc", "/v1/source-status",
                     "/api/", "/api"):
            self.get(path)
        for method, path in (("POST", "/health"), ("DELETE", "/api/guide"), ("PUT", "/api/library/items"),
                             ("PATCH", "/api/channels/{channel_id}"), ("POST", "/api/channels/{channel_id}"),
                             ("DELETE", "/api/library"), ("PUT", "/api/system/backup"), ("POST", "/"),
                             ("OPTIONS", "/api/channels"), ("HEAD", "/api/channels")):
            self.req(method, path)

        # Provider-backed without Jellyfin.
        self.get("/jellyfin/ping")
        self.get("/api/library/test")
        self.get("/api/images/items/{movie}")
        self.get("/api/images/items/{movie}?h=100")
        self.get("/api/images/items/abc")
        self.get("/api/setup/jellyfin")
        self.get("/api/setup/jellyfin/users")
        self.get("/api/setup/jellyfin-live-tv")
        self.get("/api/channels/{channel_id}/logo-suggestions")
        self.get("/api/jellyfin-collections/1")

        # Library.
        self.get("/api/library")
        self.get("/api/library/sync")
        for tab in ("movies", "shows", "videos", "flagged"):
            self.get(f"/api/library/items?tab={tab}")
            for sort in ("title", "added", "year", "runtime", "rating", "bogus"):
                self.get(f"/api/library/items?tab={tab}&sort={sort}&limit=100")
            self.get(f"/api/library/items?tab={tab}&q={{term}}")
            self.get(f"/api/library/items?tab={tab}&q={{term2}}&sort=year")
            self.get(f"/api/library/items?tab={tab}&genre={{genre}}")
            self.get(f"/api/library/items?tab={tab}&offset=100&limit=50")
        self.get("/api/library/items?tab=bogus")
        for query in ("limit=1", "limit=500", "limit=1000", "limit=0", "limit=-5", "limit=abc", "offset=-3",
                      "offset=100000", "q=", "q=%25", "q=_", "q=%22", "genre={genre2}&q={term}", "q={term}&offset=10&limit=5"):
            self.get(f"/api/library/items?{query}")
        for name in ("movie", "series", "episode", "video", "season", "missing"):
            self.get(f"/api/library/items/{{{name}}}")
        self.get("/api/library/items/999999")
        self.get("/api/library/items/-1")
        for group in fx.video_groups[:4] or [1]:
            self.ids["vg"] = (group, group)
            self.get("/api/library/groups/{vg}")
        self.get("/api/library/groups/999999")
        self.get("/api/library/groups/abc")
        self.get("/api/library/filler-folders")
        self.get("/api/library/filler-clips")
        self.get("/api/library/filler-clips?folder={folder}")
        self.get("/api/library/filler-clips?folder={folder}&q={term2}")
        self.get("/api/library/filler-clips?folder=&q={term}")
        self.get("/api/library/filler-clips?folder=/nope")
        for kind in ("movie", "series", "episode", "video", "videoGroup", "collection", "pcollection", "rule",
                     "collections", "videoSources", "bogus"):
            self.get(f"/api/library/search?kind={kind}")
            self.get(f"/api/library/search?kind={kind}&q={{term}}")
        self.get("/api/library/search")
        self.get("/api/library/search?kind=videoSources&q={term2}&offset=5&limit=10")
        self.get("/api/library/search?kind=episode&q={term}&offset=0&limit=500")
        self.get("/api/library/search?kind=movie&limit=0&offset=-1")
        self.get("/api/library/batches")

        # Rules.
        fields = (self.swift_json("/api/rules/fields") or {}).get("fields", [])
        self.get("/api/rules/fields")
        for spec in fields:
            self.ids["field"] = (spec["key"], spec["key"])
            self.get("/api/rules/suggestions?field={field}", label=f"GET /api/rules/suggestions?field={spec['key']}")
            if spec["kind"] in ("list", "text"):
                self.get("/api/rules/suggestions?field={field}&q={term2}", label=f"GET /api/rules/suggestions?field={spec['key']}&q={{term2}}")
        self.get("/api/rules/suggestions?field=watched")
        self.get("/api/rules/suggestions?field=bogus")
        self.get("/api/rules/suggestions")

        # Channels, guide, playout.
        self.get("/api/channels")
        self.get("/api/channels/lineup")
        self.get("/api/channels/next-number")
        self.get("/api/channel-groups")
        self.get("/api/channels/{channel_id}")
        for count in ("", "?count=1", "?count=50", "?count=100", "?count=abc"):
            self.get(f"/api/channels/{{channel_id}}/upnext{count}")
        self.get("/api/channels/{channel_id}/logo")
        self.get("/api/channels/999999")
        self.get("/api/channels/999999/logo")
        self.get("/api/channels/999999/upnext")
        self.get("/api/collections")
        self.get("/api/collections/1")
        self.get("/api/collections/1/publication")
        self.get("/api/collections/1/image")
        self.get("/api/playout")
        self.get_guides()
        self.get("/api/guide")
        self.get("/api/guide?includeTimeZone=1")
        self.get("/api/guide?from={t0}&to={t8d}")
        self.get("/api/guide?from={t3h}&to={t0}")
        self.get("/api/guide?from=nonsense")
        self.get("/api/guide.xml?days=0")
        self.get("/api/guide.xml?days=8")
        self.get("/api/guide.xml?days=abc&from={t0}")
        self.get("/api/now")
        self.get("/api/now?channel={channel_number}")
        self.get("/api/now?id={channel_id}")
        self.get("/api/now?channel=9999")
        self.get("/api/now?id=abc")

        # System.
        self.get("/api/system/status")
        self.get("/api/system/logs")
        self.get("/api/system/logs?limit=1")
        self.get("/api/system/logs?limit=0")
        self.get("/api/system/logs?limit=5000")
        self.get("/api/system/logs?limit=abc")
        self.get("/api/system/logs/download")
        self.get("/api/system/backup", mode="backup")

        # Tuner socket.
        self.tuner_reads()
        self.check_route_coverage()

    def get_guides(self, deep: bool = False) -> None:
        self.get("/api/guide?from={t0}&to={t3h}")
        self.get("/api/guide?from={t0iso}&to={t1d}")
        self.get("/api/guide?from={t0}&to={t3h}&raw=1")
        self.get("/api/guide?from={t0}&to={t1d}&favorites=1")
        self.get("/api/guide?from={t0}&to={t3h}&numbers=1-500")
        self.get("/api/guide?from={t0}&to={t3h}&numbers=900-800")
        self.get("/api/guide?from={t0}&to={t3h}&offset=1&limit=2")
        self.get("/api/guide?from={t0}&to={t3h}&limit=0")
        self.get("/api/guide?from={t0}&to={t3h}&group=1")
        self.get("/api/guide?from={t0}&to={t3h}&includeTimeZone=1")
        self.get("/api/guide.xml?from={t0}")
        self.get("/api/guide.xml?from={t0}&days=1")
        self.get("/api/guide.xml?from={t0}&days=7")
        self.get("/api/guide.xml?from={t0}&days=2&favorites=true&numbers=1-999")
        if deep:
            self.get("/api/guide?from={t0}&to={t8d}")

    def tuner_reads(self) -> None:
        self.get("/v1/source-status", unix=True, label="UNIX GET /v1/source-status")
        for channel_id, _ in self.fx.channels[:3] or [(1, 1)]:
            self.ids["tc"] = (channel_id, channel_id)
            self.get("/v1/channels/{tc}/now", unix=True, label="UNIX GET /v1/channels/{tc}/now")
            now = http_request(self.swift, "GET", f"/v1/channels/{channel_id}/now", unix=True)
            source = None
            try:
                source = ((now.json() or {}).get("current") or {}).get("sourcePath")
            except ValueError:
                pass
            if source:
                self.ids["tsrc"] = (source, source)
                self.get("{tsrc}", unix=True, label="UNIX GET /v1/channels/{tc}/airings/{airing}/source")
                self.req("GET", "{tsrc}", unix=True, headers={"Range": "bytes=0-99"},
                         label="UNIX GET /v1/channels/{tc}/airings/{airing}/source Range")
        self.get("/v1/channels/999999/now", unix=True, label="UNIX GET /v1/channels/999999/now")
        self.get("/v1/channels/abc/now", unix=True, label="UNIX GET /v1/channels/abc/now")
        self.get("/v1/channels/{channel_id}/airings/1/source", unix=True,
                 label="UNIX GET /v1/channels/{channel_id}/airings/1/source")
        self.get("/api/channels", unix=True, label="UNIX GET /api/channels")
        self.get("/health", unix=True, label="UNIX GET /health")

    def check_route_coverage(self) -> None:
        missing = []
        for method, pattern, listener in swift_routes():
            if method != "GET":
                continue
            regex = route_regex(pattern)
            if not any(m == "GET" and regex.match(p) and u == (listener == "unix") for m, p, u in self.cmp.requested_paths):
                missing.append(f"{method} {pattern} ({listener})")
        total = sum(1 for m, _, _ in swift_routes() if m == "GET")
        print(f"  GET route coverage: {total - len(missing)}/{total} Swift GET routes requested")
        for route in missing:
            print(f"  NOT COVERED: {route}")
            self.cmp.mismatches.append(("A", f"coverage {route}", ["GET route not requested"]))

    # Phase B --------------------------------------------------------------------------------------------------

    def programmed(self, name: str, v: Callable[[str], Any], number: int | None = None,
                   series: list[int] | None = None) -> dict:
        """A Programmed channel. Day templates, slots and filler settings use synthesized Swift Codable, which
        needs every key, so they are written out in full (as the admin sends them)."""
        fx = self.fx
        series = series or fx.series[:3] or [v("series")]
        movies = fx.movies[:6] or [v("movie")]
        tomorrow = (dt.datetime.now(zoneinfo.ZoneInfo(TZ_NAME)) + dt.timedelta(days=1)).strftime("%Y-%m-%d")
        folder = fx.values.get("folder") or None
        entries = [{"kind": "series", "refID": s} for s in series] + [{"kind": "movie", "refID": m} for m in movies]
        draft = {
            "name": name, "orderMode": "custom", "entries": entries,
            "programming": {
                "mode": "programmed", "randomStart": False, "keepPartsTogether": True, "shuffleSlots": False,
                "templates": [
                    template("weekdays", "Weekdays", match="weekdays", slots=[
                        slot("morning", entry=entries[0], order="seasonEpisode", startMinute=360, amount="count",
                             count=3, tail="filler"),
                        slot("day", order="shuffle", startMinute=600, amount="duration", minutes=240, rotation="shuffled"),
                        slot("prime", entry=entries[min(1, len(entries) - 1)], order="inOrder", startMinute=1200,
                             guide="block", title="Prime Block",
                             **({"filler": "folder", "fillerFolder": folder} if folder else {})),
                        slot("late", order="random", startMinute=1380, amount="one", tail="offAir", trim=True,
                             skipIfLate=True, discardAttempts=2),
                    ]),
                    template("weekends", "Weekends", match="weekends", slots=[
                        slot("all", order="shuffleShows", startMinute=0, rotation="ordered"),
                        slot("eve", order="miniMarathon", startMinute=1080, amount="episodeParts", guide="hidden"),
                    ]),
                ],
                "overrides": [{"date": tomorrow, "template": template("special", "Special", slots=[
                    slot("m", order="season", startMinute=0, amount="all")])}],
                "filler": filler_settings(amount="minutes", minutes=3, placement="both", order="ordered",
                                          padding="halfHour", **({"folder": folder} if folder else {}),
                                          **({"fallbackItemID": fx.videos[0]} if fx.videos else {})),
            },
        }
        if number:
            draft["number"] = number
        return draft

    def phase_b(self) -> None:
        print("Phase B: writes")
        self.cmp.phase = self.sampler.phase = "B"
        fx = self.fx
        V = lambda name: (lambda v: v(name))  # noqa: E731

        # Channel groups.
        self.req("POST", "/api/channel-groups", body={"name": "Compare Group A"}, save="g1")
        self.req("POST", "/api/channel-groups", body={"name": "Compare Group B"}, save="g2")
        self.req("POST", "/api/channel-groups", body={"name": ""}, label="POST /api/channel-groups (empty name)")
        self.req("POST", "/api/channel-groups", body={"name": "Compare Group A"}, label="POST /api/channel-groups (duplicate)")
        self.req("POST", "/api/channel-groups", raw=b"{nope", headers={"Content-Type": "application/json"},
                 label="POST /api/channel-groups (malformed)")
        self.req("PUT", "/api/channel-groups/{g2}", body={"name": "Compare Group B2"})
        self.req("PUT", "/api/channel-groups/999999", body={"name": "x"})
        self.get("/api/channel-groups")
        self.get("/api/channels/next-number")

        # Channels.
        self.req("POST", "/api/channels", label="POST /api/channels (simple series)", save="c1", save_key="channel.id",
                 body=lambda v: {"name": "Compare Simple", "entries": [{"kind": "series", "refID": v("series")}],
                                 "orderMode": "seasonEpisode", "groupIDs": [v("g1")]})
        self.req("POST", "/api/channels", label="POST /api/channels (random movies)", save="c2", save_key="channel.id",
                 body={"name": "Compare Random Movies", "number": 850, "favorite": True, "orderMode": "random",
                       "entries": [{"kind": "movie", "refID": m} for m in (fx.movies[:12] or [fx.values["movie"]])]})
        self.req("POST", "/api/channels", label="POST /api/channels (rule)", save="c3", save_key="channel.id",
                 body={"name": "Compare Rule", "orderMode": "releaseDate", "entries": [
                     {"kind": "rule", "refID": 0, "rule": {"match": "all", "rows": [
                         {"field": "genre", "op": "any", "value": [fx.values["genre"]]}]}, "ruleTypes": ["movie"]}]})
        self.req("POST", "/api/channels", label="POST /api/channels (programmed)", save="c4", save_key="channel.id",
                 body=lambda v: self.programmed("Compare Programmed", v))
        self.req("POST", "/api/channels", label="POST /api/channels (video group, linked logo)", save="c5",
                 save_key="channel.id",
                 body={"name": "Compare Videos", "orderMode": "show", "logoURL": "https://example.invalid/logo.png",
                       "entries": [{"kind": "videoGroup", "refID": g} for g in (fx.video_groups[:2] or [1])]})
        self.req("POST", "/api/channels", label="POST /api/channels (empty)", save="c8", save_key="channel.id",
                 body={"name": "Compare Empty"})
        for label, body in (
            ("missing name", {}), ("empty name", {"name": ""}), ("number 1000", {"name": "x", "number": 1000}),
            ("number 0", {"name": "x", "number": 0}), ("duplicate number", {"name": "x", "number": 850}),
            ("bad order", {"name": "x", "orderMode": "sideways"}), ("bad entry kind", {"name": "x", "entries": [{"kind": "nope", "refID": 1}]}),
            ("unknown entry", {"name": "x", "entries": [{"kind": "movie", "refID": 99999999}]}),
            ("long name", {"name": "x" * 300}), ("wrong type", {"name": 5}),
            ("bad group", {"name": "x", "groupIDs": [999999]}),
            ("too many templates", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template(f"t{i}", f"T{i}") for i in range(9)]}}),
            ("partial slot", {"name": "x", "programming": {"mode": "programmed", "templates": [
                {"id": "t", "name": "T", "slots": [{"id": "s", "minutes": 5}]}]}}),
            ("short slot", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", minutes=5)])]}}),
            ("late slot time", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", startMinute=1440)])]}}),
            ("duplicate slots", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s"), slot("s")])]}}),
            ("duplicate templates", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T"), template("t", "U")]}}),
            ("reserved template id", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("@date/x", "T")]}}),
            ("no chosen days", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", match="chosen")]}}),
            ("bad yearly date", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", match="yearly", dateStart="02-30")]}}),
            ("block without title", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", guide="block", title=" ")])]}}),
            ("folder filler without folder", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", filler="folder")])]}}),
            ("season without show", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", season=1)])]}}),
            ("slot entry not in content", {"name": "x", "programming": {"mode": "programmed", "templates": [
                template("t", "T", slots=[slot("s", entry={"kind": "movie", "refID": 1})])]}}),
            ("bad override date", {"name": "x", "programming": {"mode": "programmed", "overrides": [
                {"date": "2026-02-30", "template": template("o", "O")}]}}),
            ("duplicate override", {"name": "x", "programming": {"mode": "programmed", "templates": [template("t", "T")],
                "overrides": [{"date": "2027-01-01", "template": template("o", "O")},
                              {"date": "2027-01-01", "template": template("p", "P")}]}}),
            ("valid yearly and chosen", {"name": "Compare Calendar", "programming": {"mode": "programmed", "templates": [
                template("y", "Holidays", match="yearly", dateStart="12-20", dateEnd="01-05"),
                template("c", "Chosen", match="chosen", days=[1, 4, 7]), template("e", "Every day")]}}),
            ("programmed no templates", {"name": "Compare Default Template", "orderMode": "random", "programming": {"mode": "programmed"}}),
            ("partial filler", {"name": "x", "programming": {"filler": {"clips": 0}}}),
            ("bad filler", {"name": "x", "programming": {"filler": filler_settings(clips=0)}}),
            ("bad fallback", {"name": "x", "programming": {"filler": filler_settings(fallbackItemID=0)}}),
        ):
            rs, rp = self.req("POST", "/api/channels", body=body, label=f"POST /api/channels ({label})")
            if rs.status == 200 and rp.status == 200:
                self.ids["tmp"] = (rs.json()["channel"]["id"], rp.json()["channel"]["id"])
                self.req("DELETE", "/api/channels/{tmp}", label=f"DELETE /api/channels/{{tmp}} ({label})")
        self.req("POST", "/api/channels", raw=b"not json", headers={"Content-Type": "application/json"},
                 label="POST /api/channels (malformed)")

        # Previews and timelines.
        today = dt.datetime.now(zoneinfo.ZoneInfo(TZ_NAME)).strftime("%Y-%m-%d")
        tomorrow = (dt.datetime.now(zoneinfo.ZoneInfo(TZ_NAME)) + dt.timedelta(days=1)).strftime("%Y-%m-%d")
        self.ids["today"] = (today, today)
        series_entry = lambda v: [{"kind": "series", "refID": v("series")}]  # noqa: E731
        self.req("POST", "/api/channels/preview", label="POST /api/channels/preview (simple)",
                 body=lambda v: {"orderMode": "seasonEpisode", "entries": series_entry(v)})
        self.req("POST", "/api/channels/preview", label="POST /api/channels/preview (random, saved)",
                 body=lambda v: {"id": v("c2"), "orderMode": "random", "entries": [{"kind": "movie", "refID": m} for m in fx.movies[:12]]})
        self.req("POST", "/api/channels/preview", label="POST /api/channels/preview (programmed, dated)",
                 body=lambda v: {**{k: x for k, x in self.programmed("p", v).items() if k in ("orderMode", "entries", "programming")},
                                 "id": v("c4"), "date": tomorrow})
        self.req("POST", "/api/channels/preview", label="POST /api/channels/preview (bad date)",
                 body=lambda v: {"orderMode": "custom", "entries": series_entry(v), "date": "2026-13-01"})
        self.req("POST", "/api/channels/preview", label="POST /api/channels/preview (missing orderMode)",
                 body={"entries": []})
        for label, date in (("today", today), ("tomorrow", tomorrow), ("past", "2026-01-01")):
            self.req("POST", "/api/channels/timeline", label=f"POST /api/channels/timeline ({label})",
                     body=lambda v, date=date: {**{k: x for k, x in self.programmed("p", v).items() if k in ("orderMode", "entries", "programming")},
                                                "id": v("c4"), "date": date})
        self.req("POST", "/api/channels/timeline", label="POST /api/channels/timeline (simple)",
                 body=lambda v: {"id": v("c1"), "orderMode": "seasonEpisode", "entries": series_entry(v), "date": today})
        self.req("POST", "/api/channels/timeline", label="POST /api/channels/timeline (bad)", body={"orderMode": "custom", "entries": [], "date": "x"})

        for name in ("c1", "c2", "c3", "c4", "c5", "c8"):
            self.get(f"/api/channels/{{{name}}}")
            self.get(f"/api/channels/{{{name}}}/upnext?count=10")
        self.get("/api/channels")
        self.get("/api/channels/lineup")

        # Edits.
        self.req("PUT", "/api/channels/{c1}", label="PUT /api/channels/{c1} (edit)",
                 body=lambda v: {"name": "Compare Simple Edited", "orderMode": "show", "followCollectionOrder": False,
                                 "groupIDs": [v("g1"), v("g2")],
                                 "entries": [{"kind": "series", "refID": v("series")}, {"kind": "series", "refID": v("series2")}]})
        self.req("PUT", "/api/channels/{c4}", label="PUT /api/channels/{c4} (programming edit)",
                 body=lambda v: (lambda d: (d["programming"]["templates"][0]["slots"].pop(), d)[1])(self.programmed("Compare Programmed", v)))
        self.req("PUT", "/api/channels/{c3}", label="PUT /api/channels/{c3} (rule edit)",
                 body={"name": "Compare Rule", "orderMode": "random", "entries": [
                     {"kind": "rule", "refID": 0, "rule": {"match": "any", "expr": f'GENRE "{fx.values["genre2"]}" OR YEAR ">=2000"'},
                      "ruleTypes": ["movie", "show"]}]})
        self.req("PUT", "/api/channels/999999", body={"name": "x"})
        self.req("PUT", "/api/channels/{c1}", body={"name": ""}, label="PUT /api/channels/{c1} (invalid)")
        self.req("PUT", "/api/channels/{c1}/favorite", body={"favorite": True})
        self.req("PUT", "/api/channels/{c2}/favorite", body={"favorite": False})
        self.req("PUT", "/api/channels/{c2}/favorite", body={}, label="PUT /api/channels/{c2}/favorite (bad)")
        self.req("PUT", "/api/channels/999999/favorite", body={"favorite": True})
        self.req("POST", "/api/channels/{c1}/duplicate", save="c6", save_key="channel.id")
        self.req("POST", "/api/channels/999999/duplicate")

        # Logos.
        png = tiny_png()
        self.req("PUT", "/api/channels/{c1}/logo", raw=png, headers={"Content-Type": "image/png"})
        self.get("/api/channels/{c1}/logo")
        self.get("/api/channels")
        self.req("PUT", "/api/channels/{c2}/logo", raw=TINY_SVG, headers={"Content-Type": "image/svg+xml; charset=utf-8"},
                 label="PUT /api/channels/{c2}/logo (svg)")
        self.get("/api/channels/{c2}/logo")
        self.req("PUT", "/api/channels/{c1}/logo", raw=b"hello", headers={"Content-Type": "text/plain"},
                 label="PUT /api/channels/{c1}/logo (text)")
        self.req("PUT", "/api/channels/{c1}/logo", raw=b"", headers={"Content-Type": "image/png"},
                 label="PUT /api/channels/{c1}/logo (empty)")
        self.req("PUT", "/api/channels/{c1}/logo", raw=b"\0" * (2 * 1024 * 1024 + 10), headers={"Content-Type": "image/png"},
                 label="PUT /api/channels/{c1}/logo (too large)")
        self.req("PUT", "/api/channels/999999/logo", raw=png, headers={"Content-Type": "image/png"})
        self.req("DELETE", "/api/channels/{c1}/logo")
        self.req("DELETE", "/api/channels/999999/logo")
        self.get("/api/channels/{c1}/logo")

        # Renumbering.
        self.req("POST", "/api/channels/renumber", body={"start": 900, "step": 5}, label="POST /api/channels/renumber (preview)")
        preview = http_request(self.swift, "POST", "/api/channels/renumber", json.dumps({"start": 900, "step": 5}).encode(),
                               {"Content-Type": "application/json"})
        moves = [{"channelID": c["channelID"], "from": c["from"], "to": c["to"]} for c in preview.json().get("changes", [])] \
            if preview.status == 200 else []
        self.req("POST", "/api/channels/renumber", body={"start": 900, "step": 5, "apply": True, "expected": moves[:-1]},
                 label="POST /api/channels/renumber (stale expected)")
        self.req("POST", "/api/channels/renumber", body={"start": 900, "step": 5, "apply": True, "expected": moves},
                 label="POST /api/channels/renumber (apply)")
        self.req("POST", "/api/channels/renumber", label="POST /api/channels/renumber (group)",
                 body=lambda v: {"groupID": v("g1"), "start": 10, "step": 1, "apply": True})
        self.req("POST", "/api/channels/renumber", body={"start": 1, "step": 3}, label="POST /api/channels/renumber (bad step)")
        self.req("POST", "/api/channels/renumber", body={"start": 995, "step": 10, "apply": True},
                 label="POST /api/channels/renumber (overflow)")
        self.get("/api/channels")

        # Collections.
        self.req("POST", "/api/collections", label="POST /api/collections (manual)", save="k1",
                 body={"title": "Compare Manual", "sortBy": "alpha",
                       "entries": [{"kind": "movie", "refID": m} for m in (fx.movies[:8] or [fx.values["movie"]])]})
        self.req("POST", "/api/collections", label="POST /api/collections (rule)", save="k2",
                 body={"title": "Compare Rule Set", "sortBy": "release", "direction": "reverse", "playback": "order",
                       "ruleTypes": ["movie", "show"],
                       "rule": {"match": "all", "rows": [{"field": "genre", "op": "any", "value": [fx.values["genre"]]},
                                                         {"field": "year", "op": ">=", "value": 1990}]}})
        self.req("POST", "/api/collections", label="POST /api/collections (shows)", save="k3",
                 body={"title": "Compare Shows", "playback": "order",
                       "entries": [{"kind": "series", "refID": s} for s in (fx.series[:3] or [fx.values["series"]])]})
        for label, body in (("empty title", {"title": ""}), ("missing title", {}), ("bad sort", {"title": "x", "sortBy": "nope"}),
                            ("retired sort", {"title": "Compare Watched", "sortBy": "watched"}),
                            ("bad entry", {"title": "x", "entries": [{"kind": "rule", "refID": 1}]}),
                            ("long title", {"title": "y" * 200})):
            rs, rp = self.req("POST", "/api/collections", body=body, label=f"POST /api/collections ({label})")
            if rs.status == 200 and rp.status == 200:
                self.ids["tmpk"] = (rs.json().get("id"), rp.json().get("id"))
                self.req("DELETE", "/api/collections/{tmpk}", label=f"DELETE /api/collections/{{tmpk}} ({label})")
        self.req("POST", "/api/collections/preview", label="POST /api/collections/preview (new)",
                 body={"id": None, "draft": {"title": "P", "sortBy": "rating", "rule": {"rows": [
                     {"field": "duration", "op": ">=", "value": 60}]}}})
        self.req("POST", "/api/collections/preview", label="POST /api/collections/preview (saved)",
                 body=lambda v: {"id": v("k1"), "draft": {"title": "P", "sortBy": "duration", "direction": "reverse",
                                                          "entries": [{"kind": "movie", "refID": m} for m in fx.movies[:4]]}})
        self.req("POST", "/api/collections/preview", body={"draft": {}}, label="POST /api/collections/preview (bad)")
        self.get("/api/collections")
        for name in ("k1", "k2", "k3"):
            self.get(f"/api/collections/{{{name}}}")
        self.req("PUT", "/api/collections/{k1}", label="PUT /api/collections/{k1} (edit)",
                 body={"title": "Compare Manual Edited", "sortBy": "added", "direction": "reverse",
                       "entries": [{"kind": "movie", "refID": m} for m in fx.movies[2:10]]})
        self.req("PUT", "/api/collections/999999", body={"title": "x"})
        self.req("POST", "/api/collections/{k1}/duplicate", save="k4")
        self.req("POST", "/api/collections/999999/duplicate")
        self.get("/api/collections/{k1}/publication")
        self.req("PUT", "/api/collections/{k1}/publication", body={"enabled": True})
        self.req("PUT", "/api/collections/{k1}/publication", body={"enabled": False}, label="PUT /api/collections/{k1}/publication (off)")
        self.req("PUT", "/api/collections/999999/publication", body={"enabled": True})
        self.req("PUT", "/api/collections/{k1}/image", raw=png, headers={"Content-Type": "image/png"})
        self.get("/api/collections/{k1}/image")
        self.get("/api/collections/{k1}")
        self.req("PUT", "/api/collections/{k1}/image", raw=b"x", headers={"Content-Type": "application/pdf"},
                 label="PUT /api/collections/{k1}/image (bad type)")
        self.req("DELETE", "/api/collections/{k4}/image")
        self.req("POST", "/api/collections/{k3}/channel", body={"kind": "pcollection"}, save="c7", save_key="channel.id")
        self.req("POST", "/api/collections/{k1}/channel", raw=b"", label="POST /api/collections/{k1}/channel (no body)",
                 save="c9", save_key="channel.id")
        self.req("POST", "/api/collections/999999/channel", body={"kind": "collection"})
        self.req("POST", "/api/channels", label="POST /api/channels (PrimeTime collection)", save="c10", save_key="channel.id",
                 body=lambda v: {"name": "Compare From Collection", "orderMode": "random", "followCollectionOrder": True,
                                 "entries": [{"kind": "pcollection", "refID": v("k2")}, {"kind": "pcollection", "refID": v("k1")}]})
        self.req("POST", "/api/collections/from-jellyfin", body={"ids": ["x"]})
        self.req("POST", "/api/collections/from-jellyfin/1")
        self.get("/api/jellyfin-collections/1")
        self.get("/api/collections/{k2}")

        # Rule previews.
        for label, body in (
            ("genre rows", {"rule": {"match": "all", "rows": [{"field": "genre", "op": "any", "value": [fx.values["genre"]]}]},
                            "types": ["movie"], "limit": 10}),
            ("any rows", {"rule": {"match": "any", "rows": [{"field": "year", "op": "<=", "value": 1985},
                                                            {"field": "title", "op": "contains", "value": fx.values["term"]}]}}),
            ("expression", {"rule": {"expr": f'(GENRE "{fx.values["genre"]}" AND NOT GENRE "{fx.values["genre2"]}") OR RUNTIME ">=120"'},
                            "types": ["movie", "show", "episode", "video"], "limit": 50}),
            ("bare category", {"rule": {"expr": "MOVIE AND YEAR \">=2010\""}}),
            ("bad expression", {"rule": {"expr": 'GENRE "x" AND ('}}),
            ("unsupported keyword", {"rule": {"expr": 'COUNTRY "x"'}}),
            ("retired watched", {"rule": {"rows": [{"field": "watched", "op": "is", "value": True}]}}),
            ("days", {"rule": {"rows": [{"field": "added", "op": "withinDays", "value": 365}]}, "limit": 200}),
            ("limit 500", {"rule": {"rows": []}, "limit": 500}),
            ("show name", {"rule": {"rows": [{"field": "showName", "op": "startsWith", "value": fx.values["term2"]}]},
                           "types": ["episode"]}),
            ("missing rule", {}),
        ):
            self.req("POST", "/api/rules/preview", body=body, label=f"POST /api/rules/preview ({label})")

        self.python_only("POST", "/api/rules/preview", {"rule": {"rows": []}, "limit": -1},
                         "POST /api/rules/preview (negative limit)", 500, "swift-trap-500")

        # Batch edits fail without Jellyfin (or are refused first).
        self.req("POST", "/api/library/batch", label="POST /api/library/batch (preview)",
                 body={"itemIDs": fx.movies[:3] or [1], "edits": [{"field": "genres", "op": "add", "values": ["Compare"]}]})
        self.req("POST", "/api/library/batch", label="POST /api/library/batch (apply)",
                 body={"itemIDs": fx.movies[:3] or [1], "edits": [{"field": "tags", "op": "remove", "values": ["x"]},
                                                                  {"field": "officialRating", "op": "clear", "values": []}],
                       "apply": True})
        self.req("POST", "/api/library/batch", body={"itemIDs": [], "edits": []}, label="POST /api/library/batch (empty)")
        self.req("POST", "/api/library/batch", body={"itemIDs": [1], "edits": [{"field": "genres", "op": "set", "values": []}]},
                 label="POST /api/library/batch (invalid edit)")
        self.req("POST", "/api/library/batch", body={"itemIDs": [99999999], "edits": [{"field": "genres", "op": "clear", "values": []}]},
                 label="POST /api/library/batch (unknown item)")
        self.get("/api/library/batches")
        self.req("POST", "/api/library/batches/nope/revert")

        # Provider-backed writes.
        self.req("POST", "/api/library/sync")
        self.req("POST", "/api/library/recheck")

        # Setup calls (never reach a network: each is refused before any request).
        self.req("POST", "/api/setup/jellyfin", body={"url": "http://127.0.0.1:9", "apiKey": "x"}, label="POST /api/setup/jellyfin (no header)")
        setup = {"X-PrimeTime-Setup": "1"}
        self.req("POST", "/api/setup/jellyfin", raw=b"{", headers={**setup, "Content-Type": "application/json"},
                 label="POST /api/setup/jellyfin (malformed)")
        self.req("POST", "/api/setup/jellyfin", body={"url": "ftp://example.invalid"}, headers=setup, label="POST /api/setup/jellyfin (bad url)")
        self.req("POST", "/api/setup/jellyfin", body={"url": "http://127.0.0.1:9"}, headers=setup,
                 label="POST /api/setup/jellyfin (no key or user)")
        self.req("POST", "/api/setup/jellyfin", body={"url": "http://127.0.0.1:9", "apiKey": "bad\nkey"}, headers=setup,
                 label="POST /api/setup/jellyfin (bad key)")
        self.req("PUT", "/api/setup/jellyfin/personal-account", body={"userId": "abc"}, headers=setup)
        self.req("PUT", "/api/setup/jellyfin/personal-account", body={"userId": "abc"}, label="PUT /api/setup/jellyfin/personal-account (no header)")
        self.req("DELETE", "/api/setup/jellyfin", label="DELETE /api/setup/jellyfin (no header)")
        self.req("DELETE", "/api/setup/jellyfin", headers=setup)
        self.get("/api/setup/jellyfin")

        # Webhook (no item ids, so nothing is queued).
        hook = {"X-PrimeTime-Secret": WEBHOOK_SECRET}
        self.req("POST", "/api/hooks/jellyfin", body=[], label="POST /api/hooks/jellyfin (no secret)")
        self.req("POST", "/api/hooks/jellyfin", body=[], headers={"X-PrimeTime-Secret": "wrong"}, label="POST /api/hooks/jellyfin (wrong secret)")
        self.req("POST", "/api/hooks/jellyfin", body=[], headers=hook, label="POST /api/hooks/jellyfin (empty list)")
        self.req("POST", "/api/hooks/jellyfin", body={"NotificationType": "ItemAdded"}, headers=hook, label="POST /api/hooks/jellyfin (no item)")
        self.req("POST", "/api/hooks/jellyfin", raw=b"garbage", headers=hook, label="POST /api/hooks/jellyfin (garbage)")

        # Everything after the writes.
        self.get("/api/channels")
        self.get("/api/channels/lineup")
        self.get("/api/channel-groups")
        self.get("/api/collections")
        self.get_guides()
        self.get("/api/now?id={c1}")
        self.get("/api/now?id={c4}")
        self.get("/api/playout")
        self.get("/api/system/status")
        self.get("/api/system/logs")
        self.get("/api/library/items/{movie}")
        self.get("/api/library/items/{series}")
        self.get("/api/library/groups/{group}")
        for name in ("c1", "c4", "c7"):
            self.ids["tc"] = self.ids[name]
            self.get("/v1/channels/{tc}/now", unix=True, label="UNIX GET /v1/channels/{tc}/now")
        # The seed's uploaded logos are not part of the database copy, so its backup fails on both servers until
        # every referenced logo exists again.
        for channel_id, _ in self.fx.channels:
            self.ids["seedc"] = (channel_id, channel_id)
            self.req("PUT", "/api/channels/{seedc}/logo", raw=png, headers={"Content-Type": "image/png"},
                     label="PUT /api/channels/{seedc}/logo (seed channel)")
        self.get("/api/system/backup", mode="backup", label="GET /api/system/backup (with artwork)")

        # Deletes.
        self.req("DELETE", "/api/channels/{c2}/logo")
        for name in ("c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8", "c9", "c10"):
            self.req("DELETE", f"/api/channels/{{{name}}}")
        self.req("DELETE", "/api/channels/{c1}", label="DELETE /api/channels/{c1} (again)")
        for name in ("k1", "k2", "k3", "k4"):
            self.req("DELETE", f"/api/collections/{{{name}}}")
        self.req("DELETE", "/api/collections/{k1}", label="DELETE /api/collections/{k1} (again)")
        for name in ("g1", "g2"):
            self.req("DELETE", f"/api/channel-groups/{{{name}}}")
        self.req("DELETE", "/api/channel-groups/{g1}", label="DELETE /api/channel-groups/{g1} (again)")
        self.get("/api/channels")
        self.get("/api/collections")
        self.get("/api/channels/lineup")
        self.get("/api/library/items/{movie}")
        self.compare_db("after Phase B")

    # Phase C --------------------------------------------------------------------------------------------------

    def phase_c(self) -> None:
        print("Phase C: density")
        self.cmp.phase = self.sampler.phase = "C"
        fx = self.fx
        series = fx.series or [fx.values["series"]]
        movies = fx.movies or [fx.values["movie"]]
        groups = fx.video_groups or [fx.values["group"]]
        genres = fx.genres
        drafts: list[Any] = []
        orders = ["seasonEpisode", "show", "random", "custom", "season", "miniMarathon"]
        for i in range(12):  # single show
            drafts.append({"name": f"Density Show {i}", "orderMode": orders[i % len(orders)],
                           "entries": [{"kind": "series", "refID": series[i % len(series)]}]})
        for i in range(6):  # several shows
            picked = [series[(i * 3 + k) % len(series)] for k in range(4)]
            drafts.append({"name": f"Density Mix {i}", "orderMode": ["miniMarathon", "season", "random"][i % 3],
                           "followCollectionOrder": i % 2 == 0, "entries": [{"kind": "series", "refID": s} for s in dict.fromkeys(picked)]})
        for i in range(6):  # Smart Rules
            genre = genres[i % len(genres)]
            drafts.append({"name": f"Density Rule {i}", "orderMode": ["random", "releaseDate", "custom"][i % 3],
                           "entries": [{"kind": "rule", "refID": 0, "ruleTypes": [["movie"], ["show"], ["movie", "episode"]][i % 3],
                                        "rule": {"match": "all", "rows": [{"field": "genre", "op": "any", "value": [genre]}]}}]})
        for i in range(5):  # video groups
            drafts.append({"name": f"Density Videos {i}", "orderMode": ["show", "random", "custom"][i % 3],
                           "entries": [{"kind": "videoGroup", "refID": groups[(i + k) % len(groups)]} for k in range(1 + i % 2)]})
        for i in range(6):  # programmed
            drafts.append(lambda v, i=i: self.programmed(f"Density Programmed {i}", v,
                                                         series=[series[(i + k) % len(series)] for k in range(3)]))
        for i in range(2):  # movies
            drafts.append({"name": f"Density Movies {i}", "orderMode": ["releaseDate", "random"][i],
                           "entries": [{"kind": "movie", "refID": m} for m in movies[i * 15:(i + 1) * 15] or movies]})
        # Three collection channels.
        self.req("POST", "/api/collections", save="dk1", label="POST /api/collections (density shelf)",
                 body={"title": "Density Shelf", "sortBy": "release", "entries": [{"kind": "movie", "refID": m} for m in movies[:20]]})
        self.req("POST", "/api/collections", save="dk2", label="POST /api/collections (density rule)",
                 body={"title": "Density Rule Set", "playback": "order", "ruleTypes": ["show"],
                       "rule": {"rows": [{"field": "genre", "op": "any", "value": [genres[0]]}]}})
        for name in ("dk1", "dk2"):
            self.req("POST", f"/api/collections/{{{name}}}/channel", body={"kind": "pcollection"},
                     label=f"POST /api/collections/{{{name}}}/channel (density)")
        drafts.append(lambda v: {"name": "Density Collections", "orderMode": "random",
                                 "entries": [{"kind": "pcollection", "refID": v("dk1")}, {"kind": "pcollection", "refID": v("dk2")}]})
        for index, draft in enumerate(drafts):
            self.req("POST", "/api/channels", body=draft, label=f"POST /api/channels (density {index})")
        count = len(self.swift_json("/api/channels")["channels"])
        print(f"  {count} channels")
        self.get("/api/channels")
        self.get("/api/channels/lineup")
        self.get_guides(deep=True)
        self.get("/api/guide?from={t0}&to={t1d}&offset=10&limit=20")
        self.get("/api/system/status")
        self.get("/api/playout")
        self.get("/v1/source-status", unix=True, label="UNIX GET /v1/source-status")
        self.time_requests()
        self.compare_db("after Phase C")

    def time_requests(self) -> None:
        targets = [
            ("guide.xml days=1", "/api/guide.xml?from={t0}&days=1"),
            ("guide.xml days=3", "/api/guide.xml?from={t0}&days=3"),
            ("guide.xml days=7", "/api/guide.xml?from={t0}&days=7"),
            ("guide 3 h", "/api/guide?from={t0}&to={t3h}"),
            ("guide 24 h", "/api/guide?from={t0}&to={t1d}"),
            ("channels/lineup", "/api/channels/lineup"),
            ("channels", "/api/channels"),
            ("library movies", "/api/library/items?tab=movies"),
        ]
        for name, template in targets:
            samples: list[list[float]] = [[], []]
            for iteration in range(8):
                for side in ((0, 1) if iteration % 2 == 0 else (1, 0)):
                    response = http_request(self.servers[side], "GET", self.fill(template, side))
                    if iteration > 0 and response.status == 200:
                        samples[side].append(response.elapsed * 1000)
            self.timings.append((name, statistics.median(samples[0]) if samples[0] else float("nan"),
                                 statistics.median(samples[1]) if samples[1] else float("nan")))

    def compare_db(self, label: str) -> None:
        problems = compare_databases(self.swift.database, self.python.database)
        self.db_results.append((label, problems))
        stats = self.cmp.stats[self.cmp.phase]
        stats["compared"] += 1
        if problems:
            stats["mismatched"] += 1
            self.cmp.mismatches.append((self.cmp.phase, f"database {label}", problems))
            print(f"  MISMATCH [{self.cmp.phase}] database {label}")
            for problem in problems:
                print(f"      {problem}")
        else:
            stats["identical"] += 1
            print(f"  database {label}: every table matches")

    # Summary ----------------------------------------------------------------------------------------------------

    def report(self) -> None:
        print("\n=== Summary ===")
        for phase in sorted(self.cmp.stats):
            s = self.cmp.stats[phase]
            print(f"Phase {phase}: {s['compared']} compared, {s['identical']} identical, "
                  f"{s['matched after rules']} matched after rules ({s['key order only']} differ only in JSON key order), "
                  f"{s['mismatched']} mismatched")
        print("Normalizers (responses where they changed something):")
        for rule_id, _, _, reason in STRING_NORMALIZERS:
            print(f"  {rule_id}: {self.cmp.normalizer_fired[rule_id]}  - {reason}")
        print("Ignore rules (responses where they hid a difference):")
        for rule in self.cmp.rules:
            if rule.category == "ignore":
                print(f"  {rule.id}: {rule.fired}  - {rule.reason}")
        print("Accepted differences:")
        for rule in self.cmp.rules:
            if rule.category == "accepted":
                print(f"  {rule.id}: {rule.fired}  - {rule.reason}")
        if not any(r.category == "accepted" for r in self.cmp.rules):
            print("  (none)")
        print("Database columns excluded as wall-clock timestamps: "
              + ", ".join(f"{t}.{c}" for t in sorted(DB_TIMESTAMP_COLUMNS) for c in sorted(DB_TIMESTAMP_COLUMNS[t]))
              + "; settings values for " + ", ".join(sorted(DB_TIMESTAMP_SETTINGS)))
        print("Database JSON columns compared after parsing (Swift stores hash-ordered keys): "
              + ", ".join(f"{t}.{c}" for t in sorted(DB_UNORDERED_JSON_COLUMNS) for c in sorted(DB_UNORDERED_JSON_COLUMNS[t]))
              + f"; {ORDER_ONLY[0]} stored values differed only in key order")
        print("Database columns compared after UUID normalization: "
              + ", ".join(f"{t}.{c}" for t in sorted(DB_UUID_COLUMNS) for c in sorted(DB_UUID_COLUMNS[t])))
        if self.timings:
            print("Phase C response times, median of 7 warm requests (ms; this machine, not the NAS):")
            print(f"  {'request':<20} {'swift':>9} {'python':>9}")
            for name, swift_ms, python_ms in self.timings:
                print(f"  {name:<20} {swift_ms:9.1f} {python_ms:9.1f}")
        print("Peak RSS (MiB):")
        phases = [p for p in ("idle", "A", "B", "C", "overall") if any(p in s.peak_rss for s in self.servers)]
        print("  " + f"{'server':<8}" + "".join(f"{p:>9}" for p in phases))
        for server in self.servers:
            print("  " + f"{server.name:<8}" + "".join(f"{server.peak_rss.get(p, 0) / 1024:9.1f}" for p in phases))
        if self.cmp.mismatches:
            print(f"{len(self.cmp.mismatches)} unexplained mismatches:")
            for phase, label, problems in self.cmp.mismatches:
                print(f"  [{phase}] {label}: " + "; ".join(problems[:6]) + (" ..." if len(problems) > 6 else ""))
        else:
            print("No unexplained mismatches.")


def crosses_half_hour(start: float, end: float) -> bool:
    return int(start // 1800) != int(end // 1800)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--swift-binary", required=True, help="the Swift PrimeTimeServer binary")
    parser.add_argument("--python-cmd", help="command for the Python server (default: this interpreter -m primetime)")
    parser.add_argument("--database", help="seed primetime.sqlite (schema 12); copied, never modified")
    parser.add_argument("--work-dir", help="parent for the temporary work directory (default: system temp)")
    parser.add_argument("--phases", default="ABC", help="phases to run (default ABC)")
    parser.add_argument("--keep", action="store_true", help="keep the work directory (holds private data!)")
    parser.add_argument("--verbose", action="store_true", help="list every matching request too")
    parser.add_argument("--slow", type=float, default=5.0, help="report paired requests slower than this (s)")
    parser.add_argument("--python-delay", type=float, default=0.0,
                        help="seconds to wait after starting Swift before starting Python (calibrated automatically)")
    parser.add_argument("--retries", type=int, default=1, help="reruns when a run crossed a half-hour boundary and mismatched")
    parser.add_argument("--min-window", type=int, default=240,
                        help="wait for the next half hour if fewer seconds than this remain before it (default 240)")
    args = parser.parse_args()
    if not Path(args.swift_binary).exists():
        print(f"Swift binary not found: {args.swift_binary}", file=sys.stderr)
        return 2
    if args.database and not Path(args.database).exists():
        print("Seed database not found.", file=sys.stderr)
        return 2

    attempt = 0
    while True:
        remaining = 1800 - time.time() % 1800
        if remaining < args.min_window:
            print(f"Waiting {remaining:.0f} s for the half-hour boundary to pass ...")
            time.sleep(remaining + 3)
        work = Path(tempfile.mkdtemp(prefix="pt-compare-", dir=args.work_dir))
        run = Run(args, work)
        try:
            run.start()
            print(f"Servers: swift port {run.swift.port}, python port {run.python.port}; work dir {work}")
            run.prepare()
            if "A" in args.phases:
                run.phase_a()
            if "B" in args.phases:
                run.phase_b()
            if "C" in args.phases:
                run.phase_c()
        finally:
            run.stop()
            ended = time.time()
            if not args.keep:
                shutil.rmtree(work, ignore_errors=True)
        run.report()
        if run.cmp.mismatches and crosses_half_hour(run.started_at, ended) and attempt < args.retries:
            attempt += 1
            print("\nThe run crossed a half-hour boundary; retrying.\n")
            continue
        return 1 if run.cmp.mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
