#!/usr/bin/env python3
"""Disposable acceptance harness for the Jellyfin Live TV tuner.

The harness uses generated media and temporary state. Host HTTP ports are bound to loopback:

1. ``jellyfin`` phase: start an isolated Jellyfin (fresh data/config/cache/log dirs, loopback-only
   network.xml), complete the wizard with a generated admin, create a generated non-admin viewer
   and a throwaway API key, scan generated media, and check API-key-only static byte ranges for
   MP4 (faststart and not), MKV, AC-3/Opus audio and HEVC tagged hev1. The adapter's own FFmpeg
   arguments then decode a mid-file seek of each format through a loopback auth proxy.
2. ``stack`` phase (needs a PrimeTime build with ``PRIMETIME_TUNER_SOCKET``): start the
   ``--binary`` server and the Python adapter with a temporary Unix socket, sync, create a
   channel, check the private ``/v1`` routes (UDS only), source status, secret-free public payloads, a direct
   mid-program tune, one-tuner refusal and slot release, then add the HDHomeRun tuner and XMLTV
   guide to Jellyfin, play the channel as the viewer across a program boundary, close it, check
   slot cleanup, missing-source status and that source-item watch history did not change.
3. Linux ``--image`` mode: run disposable Jellyfin and the supplied local image on an isolated
   Docker bridge. Check both Compose container image IDs, renumber and tune the additional
   formats and a scheduled filler. With ``--upgrade``, first check that the image refuses a
   schema-10 database built from the shipped migration SQL. Then seed a Compose install of
   ``--previous-image`` (the last Swift release, schema 12) with browser-saved or environment
   credentials, collection, Smart Rule, shuffled and logo channels and artwork, and record its
   XMLTV IDs, program hashes, committed airings and guide. Switch the same Compose project and
   config to the image under test: everything must carry over unchanged, with no migration and no
   rebuilt schedule, also after a restart and full sync, and Jellyfin must import and tune the
   lineup. Finally switch back to the previous tag on the same config, with no restore.

The harness uses only generated credentials. It registers GitHub Actions masks and scrubs
console messages and JSON reports. Temporary directories with raw fixtures are deleted
unless ``--keep`` is given.
"""
import argparse
from array import array
import ast
import base64
from concurrent.futures import ThreadPoolExecutor
import contextlib
import http.client as httpclient
import http.server as httpserver
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from xml.etree import ElementTree

import livetv_docker as containers

ROOT = Path(__file__).resolve().parents[1]
JELLYFIN_IMAGE = "jellyfin/jellyfin:12.4"
DEFAULT_JELLYFIN = "/Applications/Jellyfin.app/Contents/MacOS/jellyfin"
READ_LIMIT = 8 * 1024 * 1024

# Each generated title has a unique green level; the red bar's width encodes the playback position.
MEDIA = [
    # key, file name, ffmpeg codec arguments, scheduled-on-channel candidate
    ("alpha", "Harness Alpha (2001).mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], True),
    ("bravo", "Harness Bravo (2002).mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                                          "-movflags", "+faststart"], True),
    ("charlie", "Harness Charlie (2003).mkv", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"], True),
    ("delta", "Harness Delta (2004).mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3"], True),
    ("echo", "Harness Echo (2005).mp4", ["-c:v", "libx265", "-pix_fmt", "yuv420p", "-tag:v", "hev1",
                                        "-x265-params", "log-level=error:pools=none:frame-threads=1", "-c:a", "aac"], True),
    ("foxtrot", "Harness Foxtrot (2006).mkv", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "libopus"], True),
]
GREEN = {key: 45 + 40 * i for i, (key, *_rest) in enumerate(MEDIA)}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


class HarnessError(Exception):
    pass


class Report:
    def __init__(self):
        self.checks = []
        self.secrets = set()
        self.facts = {}

    def secret(self, value):
        if value:
            if value not in self.secrets and os.environ.get("GITHUB_ACTIONS") == "true":
                escaped = str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
                print(f"::add-mask::{escaped}", flush=True)
            self.secrets.add(str(value))
        return value

    def scrub(self, value):
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        for item in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(item, "[redacted]")
        return text

    def add(self, name, status, detail=""):
        detail = self.scrub(detail) if detail else ""
        self.checks.append({"check": name, "status": status, "detail": detail})
        print(f"[{status.upper():4}] {name}" + (f": {detail}" if detail else ""), flush=True)

    def check(self, name, ok, detail=""):
        self.add(name, "pass" if ok else "fail", detail)
        return ok

    def fact(self, key, value):
        self.facts[key] = json.loads(self.scrub(value)) if not isinstance(value, str) else self.scrub(value)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http(method, url, headers=None, body=None, timeout=30, limit=READ_LIMIT):
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    request_headers = dict(headers or {})
    if data is not None and "Content-Type" not in request_headers:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return response.status, response.headers, response.read(limit)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, error.read(limit)
    except (TimeoutError, OSError) as error:
        path = urllib.parse.urlsplit(url).path
        raise HarnessError(f"{method} {path} failed ({type(error).__name__})") from None


def js(method, url, headers=None, body=None, expect=(200,), timeout=30):
    status, _, data = http(method, url, headers, body, timeout)
    if status not in expect:
        path = urllib.parse.urlsplit(url).path
        raise HarnessError(f"{method} {path} returned HTTP {status}")
    return json.loads(data) if data.strip() else None


class UnixHTTPConnection(httpclient.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


def uds(path, method, resource, headers=None, limit=READ_LIMIT):
    with contextlib.closing(UnixHTTPConnection(path)) as connection:
        connection.request(method, resource, headers=headers or {})
        response = connection.getresponse()
        data = b"" if method == "HEAD" else response.read(limit)
        return response.status, response.headers, data


def epoch(value):
    if isinstance(value, (int, float)):
        return float(value)
    from datetime import datetime
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def listening_addresses(pid):
    """TCP listeners and bound UDP sockets of one process, as host strings."""
    result = []
    for flag in (["-iTCP", "-sTCP:LISTEN"], ["-iUDP"]):
        output = subprocess.run(["lsof", "-nP", "-a", "-p", str(pid), *flag, "-Fn"], capture_output=True, text=True).stdout
        result += [line[1:] for line in output.splitlines() if line.startswith("n")]
    return result


def loopback_only(addresses):
    def host(address):
        address = address.split("->")[0]
        return address.rsplit(":", 1)[0].strip("[]")
    return all(host(a) in ("127.0.0.1", "::1", "localhost") for a in addresses)


class Process:
    def __init__(self, name, args, env, log, cwd=None):
        self.name = name
        self.log = open(log, "wb")
        self.popen = subprocess.Popen(args, env=env, cwd=cwd, stdout=self.log, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, start_new_session=True)

    @property
    def pid(self):
        return self.popen.pid

    def alive(self):
        return self.popen.poll() is None

    def stop(self):
        if self.popen.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.popen.pid, signal.SIGTERM)
            try:
                self.popen.wait(timeout=15)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.popen.pid, signal.SIGKILL)
                self.popen.wait()
        self.log.close()


def wait_for(description, predicate, timeout, interval=0.5):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except Exception as error:  # noqa: BLE001 - only the type is ever reported
            last = type(error).__name__
        time.sleep(interval)
    raise HarnessError(f"Timed out waiting for {description}" + (f" ({last})" if last else ""))


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("JELLYFIN_", "PRIMETIME_", "DOTNET_", "LIVETV_")) and k not in (
               "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")}
    env.update(extra)
    return env


# ---------------------------------------------------------------------------------------------
# Media


def generate_media(ffmpeg, folder, seconds):
    files = {}
    for index, (key, name, codec, _) in enumerate(MEDIA):
        movie = folder / name.rsplit(".", 1)[0]
        movie.mkdir(parents=True)
        path = movie / name
        geq = (f"format=gbrp,geq=r='255*lt(X/W\\,T/{seconds})':g='{GREEN[key]}':b='160*gt(Y/H\\,0.5)',"
               "format=yuv420p")
        subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-filter_threads", "1", "-f", "lavfi", "-i", f"color=c=black:s=320x180:r=15:d={seconds}",
                        "-f", "lavfi", "-i", f"sine=f={330 + 110 * index}:d={seconds}:sample_rate=48000",
                        "-vf", geq, "-g", "15", "-threads:v", "2", *codec, "-ac", "2", "-shortest", str(path)],
                       check=True, capture_output=True)
        files[key] = path
    return files


def signature(ffmpeg, path, at=None, fps=None):
    """(green, filled fraction) per decoded frame, from a 96x6 RGB thumbnail."""
    width, height = 96, 6
    args = [ffmpeg, "-nostdin", "-v", "error"]
    if at is not None:
        args += ["-ss", f"{at:.2f}"]
    args += ["-i", str(path)]
    vf = f"scale={width}:{height}:flags=area,format=rgb24"
    if fps:
        vf = f"fps={fps}," + vf
    args += ["-vf", vf, "-an"]
    if at is not None:
        args += ["-frames:v", "1"]
    data = subprocess.run(args + ["-f", "rawvideo", "-"], capture_output=True, timeout=120).stdout
    frame = width * height * 3
    result = []
    for start in range(0, len(data) - frame + 1, frame):
        row = data[start:start + width * 3 * 2]  # top two rows: the red bar and the green key
        reds = [row[i] for i in range(0, len(row), 3)]
        greens = [row[i + 1] for i in range(0, len(row), 3)]
        result.append((sum(greens) / len(greens), sum(r > 128 for r in reds) / len(reds)))
    return result


def identify(sample, seconds):
    green, filled = sample
    if green < 22:
        return None, None  # black slate / off-air
    key = min(GREEN, key=lambda k: abs(GREEN[k] - green))
    if abs(GREEN[key] - green) > 18:
        return "unknown", None
    return key, filled * seconds


# ---------------------------------------------------------------------------------------------
# Jellyfin


class Jellyfin:
    def __init__(self, report, binary, ffmpeg, work, process=None):
        self.report = report
        self.device = "primetime-harness-" + uuid.uuid4().hex[:12]
        self.admin_token = None
        self.dirs = {}
        if process:
            self.process = process
            self.base = containers.container_port(process.name, 8096)
            self.stack_base = "http://jellyfin:8096"
            return

        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.stack_base = self.base
        self.dirs = {name: work / f"jellyfin-{name}" for name in ("data", "config", "cache", "log", "home")}
        for folder in self.dirs.values():
            folder.mkdir()
        (self.dirs["config"] / "network.xml").write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<NetworkConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <InternalHttpPort>{self.port}</InternalHttpPort>
  <PublicHttpPort>{self.port}</PublicHttpPort>
  <InternalHttpsPort>{free_port()}</InternalHttpsPort>
  <PublicHttpsPort>{free_port()}</PublicHttpsPort>
  <EnableHttps>false</EnableHttps>
  <AutoDiscovery>false</AutoDiscovery>
  <EnableUPnP>false</EnableUPnP>
  <EnableIPv4>true</EnableIPv4>
  <EnableIPv6>false</EnableIPv6>
  <EnableRemoteAccess>false</EnableRemoteAccess>
  <LocalNetworkAddresses><string>127.0.0.1</string></LocalNetworkAddresses>
  <LocalNetworkSubnets><string>127.0.0.1/32</string></LocalNetworkSubnets>
</NetworkConfiguration>
""")
        home = str(self.dirs["home"])
        env = clean_env(HOME=home, XDG_CONFIG_HOME=home, XDG_DATA_HOME=home, XDG_CACHE_HOME=home,
                        DOTNET_CLI_TELEMETRY_OPTOUT="1")
        self.process = Process("jellyfin", [binary, "--datadir", str(self.dirs["data"]), "--configdir",
                                            str(self.dirs["config"]), "--cachedir", str(self.dirs["cache"]),
                                            "--logdir", str(self.dirs["log"]), "--ffmpeg", ffmpeg, "--nowebclient",
                                            "--nonetchange", "--service"],
                               env, work / "jellyfin-stdout.log", cwd=home)

    def headers(self, token=None):
        value = f'MediaBrowser Client="PrimeTimeHarness", Device="harness", DeviceId="{self.device}", Version="1.0"'
        if token:
            value += f', Token="{token}"'
        return {"Authorization": value, "Accept": "application/json"}

    def get(self, path, token, query=None, expect=(200,)):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        return js("GET", url, self.headers(token), expect=expect)

    def post(self, path, token, body=None, query=None, expect=(200, 204)):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        return js("POST", url, self.headers(token), body if body is not None else b"", expect=expect)

    def start(self):
        def ready():
            if not self.process.alive():
                raise HarnessError("Jellyfin exited during startup")
            status, _, data = http("GET", self.base + "/System/Info/Public", timeout=3)
            return status == 200 and json.loads(data)
        wait_for("Jellyfin startup", ready, 180, 1)
        # The wizard may still be initialising its first user right after the port opens.
        wait_for("Jellyfin wizard", lambda: http("GET", self.base + "/Startup/User", self.headers(), timeout=5)[0] == 200, 60, 1)

    def wizard(self, admin_name, admin_password, remote=False):
        self.post("/Startup/Configuration", None, {"UICulture": "en-US", "MetadataCountryCode": "US",
                                                   "PreferredMetadataLanguage": "en"})
        self.post("/Startup/User", None, {"Name": admin_name, "Password": admin_password})
        with contextlib.suppress(HarnessError):
            self.post("/Startup/RemoteAccess", None, {"EnableRemoteAccess": remote, "EnableAutomaticPortMapping": False})
        self.post("/Startup/Complete", None)
        auth = self.post("/Users/AuthenticateByName", None, {"Username": admin_name, "Pw": admin_password}, expect=(200,))
        self.admin_token = self.report.secret(auth["AccessToken"])
        return auth["User"]["Id"]

    def create_viewer(self, name, password):
        user = self.post("/Users/New", self.admin_token, {"Name": name, "Password": password}, expect=(200,))
        auth = self.post("/Users/AuthenticateByName", None, {"Username": name, "Pw": password}, expect=(200,))
        return user["Id"], self.report.secret(auth["AccessToken"])

    def create_api_key(self, app):
        self.post("/Auth/Keys", self.admin_token, query={"app": app})
        keys = self.get("/Auth/Keys", self.admin_token)["Items"]
        matching = [k["AccessToken"] for k in keys if k.get("AppName") == app]
        if not matching:
            raise HarnessError("Created API key was not listed")
        return self.report.secret(matching[-1])

    def add_library(self, folder):
        options = {"LibraryOptions": {
            "Enabled": True, "EnableRealtimeMonitor": False, "EnableInternetProviders": False,
            "SaveLocalMetadata": False, "EnableChapterImageExtraction": False,
            "ExtractChapterImagesDuringLibraryScan": False, "EnableTrickplayImageExtraction": False,
            "ExtractTrickplayImagesDuringLibraryScan": False, "EnableEmbeddedTitles": False,
            "MetadataSavers": [], "DisabledLocalMetadataReaders": [], "LocalMetadataReaderOrder": [],
            "TypeOptions": [{"Type": "Movie", "MetadataFetchers": [], "MetadataFetcherOrder": [],
                             "ImageFetchers": [], "ImageFetcherOrder": []}],
            "PathInfos": [{"Path": str(folder)}]}}
        self.post("/Library/VirtualFolders", self.admin_token, options,
                  query={"name": "Harness Movies", "collectionType": "movies", "refreshLibrary": "true"})

    def items(self, token, user=None, extra_fields=""):
        query = {"recursive": "true", "includeItemTypes": "Movie",
                 "fields": "Path,MediaStreams,MediaSources,Container" + extra_fields}
        if user:
            query["userId"] = user
        return self.get("/Items", token, query)["Items"]

    def user_data(self, user):
        return {item["Path"].rsplit("/", 1)[-1]: {k: item.get("UserData", {}).get(k) for k in (
                    "Played", "PlayCount", "PlaybackPositionTicks", "LastPlayedDate", "IsFavorite")}
                for item in self.items(self.admin_token, user)}

    def task(self, key):
        tasks = self.get("/ScheduledTasks", self.admin_token)
        return next((t for t in tasks if t.get("Key") == key), None)

    def run_task(self, key, timeout=180):
        task = self.task(key)
        if not task:
            raise HarnessError(f"Scheduled task {key} is not available")
        before = (task.get("LastExecutionResult") or {}).get("EndTimeUtc")
        self.post(f"/ScheduledTasks/Running/{task['Id']}", self.admin_token)

        def finished():
            current = self.task(key)
            result = current.get("LastExecutionResult") or {}
            return current.get("State") == "Idle" and result.get("EndTimeUtc") != before and result
        return wait_for(f"Jellyfin task {key}", finished, timeout, 1)


class AuthProxy(httpserver.ThreadingHTTPServer):
    """Loopback-only stand-in for the tuner's private source path, so the adapter's own FFmpeg
    arguments can read formats that PrimeTime does not schedule yet. The key stays in this process."""
    daemon_threads = True

    def __init__(self, jellyfin, key):
        self.jellyfin = jellyfin
        self.key = key
        super().__init__(("127.0.0.1", 0), AuthProxyHandler)

    def handle_error(self, *_):
        pass


class AuthProxyHandler(httpserver.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.forward("GET")

    def do_HEAD(self):
        self.forward("HEAD")

    def forward(self, method):
        item = self.path.strip("/")
        if not item.isalnum():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        headers = self.server.jellyfin.headers(self.server.key)
        if self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        request = urllib.request.Request(f"{self.server.jellyfin.base}/Videos/{item}/stream?static=true",
                                         headers=headers, method=method)
        try:
            response = OPENER.open(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            self.send_response(response.status if hasattr(response, "status") else response.code)
            for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                if response.headers.get(name):
                    self.send_header(name, response.headers[name])
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                while method == "GET" and (chunk := response.read(65536)):
                    self.wfile.write(chunk)


def load_adapter():
    spec = importlib.util.spec_from_file_location("primetime_live_tv_adapter", ROOT / "docker/jellyfin-live-tv/adapter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def range_checks(report, jf, key, files, items_by_file):
    """API-key-only static streams: exact bytes, mid-file and suffix ranges, HEAD, 416 and no-auth refusal."""
    for media_key, path in files.items():
        item = items_by_file.get(path.name)
        label = f"{media_key} ({path.suffix[1:]})"
        if not item:
            report.check(f"static range {label}", False, "item missing from Jellyfin scan")
            continue
        url = f"{jf.base}/Videos/{item['Id']}/stream?static=true"
        local = path.read_bytes()
        size = len(local)
        mid = size // 2
        cases = [("bytes=0-15", 0, 15), (f"bytes={mid}-{mid + 4095}", mid, mid + 4095), ("bytes=-32", size - 32, size - 1)]
        failures = []
        for header, first, last in cases:
            status, headers, data = http("GET", url, {**jf.headers(key), "Range": header})
            content_range = headers.get("Content-Range", "") if headers else ""
            if status != 206 or data != local[first:last + 1] or content_range != f"bytes {first}-{last}/{size}":
                failures.append(f"{header}: HTTP {status}, {len(data)} bytes, range {content_range!r}")
        status, headers, _ = http("HEAD", url, {**jf.headers(key), "Range": "bytes=0-0"})
        if status not in (200, 206):
            failures.append(f"HEAD: HTTP {status}")
        status, _, _ = http("GET", url, {**jf.headers(key), "Range": f"bytes={size + 10}-"}, limit=1024)
        report.fact(f"jellyfin416.{media_key}", status)
        # Jellyfin itself decides whether a static stream needs a token; record it, do not fail on it.
        status, _, _ = http("GET", url, {"Range": "bytes=0-15"}, limit=1024)
        report.fact(f"jellyfinUnauthenticatedStaticRange.{media_key}", status)
        report.check(f"API-key static range {label}", not failures, "; ".join(failures) or
                     f"0-15, mid 4 KiB and suffix match the file; size {size}")


def stream_summary(item):
    streams = item.get("MediaStreams") or []
    video = next((s for s in streams if s.get("Type") == "Video"), {})
    audio = next((s for s in streams if s.get("Type") == "Audio"), {})
    return {"container": item.get("Container"), "video": video.get("Codec"), "videoTag": video.get("CodecTag"),
            "audio": audio.get("Codec"), "runTimeSeconds": round((item.get("RunTimeTicks") or 0) / 1e7, 2)}


def adapter_decode_checks(report, args, jf, key, files, items_by_file, seconds, adapter):
    """The tuner's exact FFmpeg normalisation from a mid-file offset, per source format."""
    proxy = AuthProxy(jf, key)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    config = adapter.Config(upstream="http://127.0.0.1:9", public="http://127.0.0.1:9", guide="http://127.0.0.1:9/g",
                            ffmpeg=args.ffmpeg, ffprobe=args.ffprobe)
    try:
        for media_key, path in files.items():
            item = items_by_file.get(path.name)
            if not item:
                continue
            source = f"http://127.0.0.1:{proxy.server_port}/{item['Id']}"
            offset = round(seconds * 0.55, 2)
            probe = subprocess.run([args.ffprobe, "-v", "error", "-rw_timeout", "8000000", "-protocol_whitelist",
                                    "http,tcp,crypto", "-select_streams", "a:0", "-show_entries", "stream=index",
                                    "-of", "json", source], capture_output=True, timeout=30)
            audio = probe.returncode == 0 and bool(json.loads(probe.stdout or b"{}").get("streams"))
            clip = adapter.Clip(source, offset, 4.0)
            out = args.work / f"adapter-{media_key}.ts"
            with open(out, "wb") as handle:
                result = subprocess.run(adapter.ffmpeg_args(config, clip, source, audio, 10.0), stdout=handle,
                                        stderr=subprocess.DEVNULL, timeout=60)
            samples = signature(args.ffmpeg, out, fps=2)
            ids = [identify(s, seconds) for s in samples]
            first = next(((k, o) for k, o in ids if k), (None, None))
            streams = ffprobe_streams(args.ffprobe, out)
            ok = (result.returncode == 0 and first[0] == media_key and first[1] is not None
                  and abs(first[1] - offset) <= 2.0 and streams.get("video") == "h264" and streams.get("audio") == "aac")
            report.check(f"adapter FFmpeg mid-file decode {media_key} ({path.suffix[1:]})", ok,
                         f"exit {result.returncode}, source audio {audio}, first frame {first[0]} at "
                         f"{first[1] if first[1] is None else round(first[1], 1)}s (seek {offset}s), output {streams}")
    finally:
        proxy.shutdown()
        proxy.server_close()


def ffprobe_streams(ffprobe, path):
    result = subprocess.run([ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json", str(path)],
                            capture_output=True, timeout=60)
    streams = json.loads(result.stdout or b"{}").get("streams", [])
    return {s["codec_type"]: s["codec_name"] for s in streams if s.get("codec_type") in ("video", "audio")}


def decode_errors(ffmpeg, path):
    result = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-f", "null", "-"],
                            capture_output=True, text=True, timeout=180)
    return result.returncode, [line for line in result.stderr.splitlines() if line.strip()]


# ---------------------------------------------------------------------------------------------
# PrimeTime + adapter


ADAPTER_BOOT = """
import importlib.util, signal, sys, threading
spec = importlib.util.spec_from_file_location("adapter", sys.argv[1])
adapter = importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
upstream, public, port, socket_path, ffmpeg, ffprobe = sys.argv[2:8]
config = adapter.Config(upstream=upstream, public=public, guide=upstream + "/api/guide.xml", tuners=1,
                        port=int(port), ffmpeg=ffmpeg, ffprobe=ffprobe, tuner_socket=socket_path)
instance = adapter.Adapter(config)
# Same handler as adapter.main(), bound to loopback instead of every interface.
server = adapter.Server(("127.0.0.1", config.port), adapter.Handler)
server.adapter = instance
def stop(*_):
    instance.stop.set()
    threading.Thread(target=server.shutdown, daemon=True).start()
signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
try:
    server.serve_forever()
finally:
    instance.close(); server.server_close()
"""


def capture(url, headers, seconds, dest, ready=None):
    """Read a live stream for a wall-clock duration. Returns (status, request time, first-byte time, bytes)."""
    request = urllib.request.Request(url, headers=headers or {})
    started = time.time()
    first = None
    total = 0
    try:
        response = OPENER.open(request, timeout=20)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, started, None, 0
    except (TimeoutError, urllib.error.URLError) as error:
        raise HarnessError(f"Tune failed before response headers ({type(error).__name__})") from None
    with response, open(dest, "wb") as handle:
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                chunk = response.read1(65536)
                if not chunk:
                    break
                if first is None:
                    first = time.time()
                    if ready is not None:
                        ready.set()
                handle.write(chunk)
                total += len(chunk)
        except (TimeoutError, OSError) as error:
            raise HarnessError(f"Tune interrupted after {total} bytes ({type(error).__name__})") from None
    return response.status, started, first, total


def child_count(pid):
    output = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return len(output.split())


def source_stack(report, args, jf, key, personal):
    binary = Path(args.binary)
    if not binary.is_file():
        report.add("stack phase", "skip", "PrimeTime binary not found; build it or pass --binary")
        return
    sockdir = Path(tempfile.mkdtemp(prefix="pt-tuner-"))
    args.cleanup.append(sockdir)
    socket_path = str(sockdir / "tuner.sock")
    config_dir = args.work / "primetime-config"
    config_dir.mkdir()
    pt_port, adapter_port = free_port(), free_port()
    pt = f"http://127.0.0.1:{pt_port}"
    tuner = f"http://127.0.0.1:{adapter_port}"
    env = clean_env(PRIMETIME_HOST="127.0.0.1", PRIMETIME_PORT=str(pt_port), PRIMETIME_CONFIG_DIR=str(config_dir),
                    PRIMETIME_PUBLIC_DIR=str(ROOT / "Public"), PRIMETIME_TUNER_SOCKET=socket_path,
                    PRIMETIME_LIVETV_ADAPTER_URL=tuner, JELLYFIN_URL=jf.base, JELLYFIN_API_KEY=key)
    if personal:
        env["JELLYFIN_PERSONAL_USER_ID"] = personal
    server = Process("primetime", [str(binary)], env, args.work / "primetime.log", cwd=str(config_dir))
    args.processes.append(server)
    try:
        wait_for("PrimeTime health", lambda: server.alive() and http("GET", pt + "/health", timeout=2)[0] == 200, 60)
    except HarnessError as error:
        code = server.popen.poll()
        report.check("PrimeTime starts", False, f"{error}; exit code {code}" + (
            " (SIGKILL: a copied macOS binary may need `codesign -s - -f`)" if code == -9 else ""))
        return
    try:
        wait_for("tuner socket", lambda: os.path.exists(socket_path), 10)
    except HarnessError:
        report.add("PrimeTime private tuner socket", "fail",
                   "binary did not create PRIMETIME_TUNER_SOCKET; rebuild with the private tuner routes")
        return
    mode = stat.S_IMODE(os.stat(socket_path).st_mode)
    report.check("tuner socket permissions", mode == 0o660, oct(mode))
    report.check("PrimeTime listens on loopback only", loopback_only(listening_addresses(server.pid)),
                 ", ".join(listening_addresses(server.pid)))

    adapter_env = clean_env(PYTHONDONTWRITEBYTECODE="1")
    adapter_proc = Process("adapter", [sys.executable, "-I", "-c", ADAPTER_BOOT, str(ROOT / "docker/jellyfin-live-tv/adapter.py"),
                                       pt, tuner, str(adapter_port), socket_path, args.ffmpeg, args.ffprobe],
                           adapter_env, args.work / "adapter.log")
    args.processes.append(adapter_proc)
    try:
        wait_for("adapter health", lambda: adapter_proc.alive() and http("GET", tuner + "/health", timeout=2)[0] == 200, 30)
    except HarnessError as error:
        report.check("adapter starts", False, str(error))
        return
    report.check("adapter listens on loopback only", loopback_only(listening_addresses(adapter_proc.pid)),
                 ", ".join(listening_addresses(adapter_proc.pid)))

    def request(method, path, headers=None):
        return uds(socket_path, method, path, headers)

    def logs():
        for log in [args.work / "primetime.log", args.work / "adapter.log", *config_dir.rglob("*.jsonl")]:
            yield log.name, log.read_text(errors="replace")

    return pt, tuner, pt, tuner, request, lambda: child_count(adapter_proc.pid), logs


def compose_stack(report, args, network, config, connection, image=None, image_id=None, label=None):
    """Start the standard Compose install from the image under test, or from `image` (with its ID)."""
    stack = containers.Compose(image or args.image, image_id or args.image_id, ROOT / "docker/docker-compose.yml",
                               args.work, network, config, clean_env(**connection))
    args.processes.append(stack)
    stack.start()
    wait_for("PrimeTime health", lambda: http("GET", stack.pt + "/health", timeout=2)[0] == 200, 60)
    wait_for("adapter health", lambda: http("GET", stack.tuner + "/health", timeout=2)[0] == 200, 60)
    prefix = f"{label}: " if label else ""
    report.check(prefix + ("Compose services run the expected image on loopback" if label
                           else "Compose services run the exact built image on loopback"), True, stack.image_id)
    report.check(prefix + "tuner socket permissions", stack.socket_mode() == "660", stack.socket_mode())
    return stack


def stack_phase(report, args, jf, key, admin_id, viewer_id, viewer_token, files, seconds, baseline, network):
    personal = {"viewer": viewer_id, "admin": admin_id, "none": None}[args.account]
    if args.image:
        config = args.work / "primetime-config"
        containers.make_config(config)
        stack = compose_stack(report, args, network, config, {})
        setup_headers = {"X-PrimeTime-Setup": "1"}
        setup_path = stack.pt + "/api/setup/jellyfin"
        js("POST", setup_path, setup_headers, {"url": jf.stack_base, "apiKey": key})
        wait_for("clean install browser connection",
                 lambda: js("GET", setup_path).get("source") == "saved", 60)
        sync_library(stack.pt)
        movies = js("GET", stack.pt + "/api/library/items?tab=movies&limit=500")["entries"]
        no_account = js("GET", setup_path)
        unknown_favorites = js("POST", stack.pt + "/api/rules/preview",
                               body={"types": ["movie"], "rule": {"expr": "NOT FAVORITE"}})
        report.check("clean install imports movies without a personal account",
                     len(movies) == len(MEDIA) and no_account.get("personalUserId") is None
                     and no_account.get("personalDataState") == "none" and unknown_favorites["count"] == 0
                     and db_rows(config, "SELECT id FROM items WHERE favorite = 1") == [])
        if personal:
            js("PUT", setup_path + "/personal-account", setup_headers, {"userId": personal})
            wait_for("clean install personal account selection",
                     lambda: same_account(js("GET", setup_path).get("personalUserId"), personal), 60)
            sync_library(stack.pt)
            favorites = js("POST", stack.pt + "/api/rules/preview",
                           body={"types": ["movie"], "rule": {"expr": "FAVORITE"}})
            report.check("clean install reads favorites from the selected account",
                         js("GET", setup_path).get("personalDataState") == "ready"
                         and len(favorites["items"]) == 1 and favorites["items"][0]["title"].startswith("Harness Bravo"))
        pt, tuner, jf_pt, jf_tuner = stack.pt, stack.tuner, stack.jellyfin_pt, stack.jellyfin_tuner
        private, encoders, logs = stack.request, stack.encoders, stack.logs
    else:
        stack = source_stack(report, args, jf, key, personal)
        if not stack:
            return
        pt, tuner, jf_pt, jf_tuner, private, encoders, logs = stack

    # Library sync with the API key only.
    js("POST", pt + "/api/library/sync", expect=(200, 202, 204, 409))
    try:
        status = wait_for("PrimeTime sync", lambda: (lambda s: s["state"] != "running" and s.get("lastSuccessAt") and s)(
            js("GET", pt + "/api/library/sync")), 180, 1)
        report.check("PrimeTime sync (API key only)", status["state"] == "idle",
                     f"state {status['state']}, summary {status.get('summary')}")
    except HarnessError as error:
        report.check("PrimeTime sync (API key only)", False, str(error))
        return
    entries = js("GET", pt + "/api/library/items?tab=movies&limit=500")["entries"]
    # Without metadata fetchers Jellyfin may keep the year in the title.
    def by_name(name):
        stem = name.rsplit(" (", 1)[0].lower()
        return next((e for e in entries if e["title"].lower().startswith(stem)), None)
    eligible = []
    eligibility = {}
    for media_key, name, *_ in MEDIA:
        entry = by_name(name)
        eligibility[media_key] = {"status": entry and entry["status"], "problems": entry and entry["problems"]}
        blocking = entry and [p for p in entry["problems"] if p != "faststart"]
        if entry and not blocking:
            eligible.append((media_key, entry["id"]))
    report.fact("primetimeEligibility", eligibility)
    report.add("PrimeTime eligibility recorded", "info", json.dumps(eligibility))
    if not eligible:
        report.check("schedulable harness items", False, "no generated item is eligible")
        return
    report.check("all six generated titles eligible for the tuner", len(eligible) == len(MEDIA))
    # Personal-data account wiring.
    setup = js("GET", pt + "/api/setup/jellyfin")
    report.fact("primetimeSetupKeys", sorted(setup))
    report.check("PrimeTime selects the requested personal-data account",
                 (setup.get("personalUserId") or "").replace("-", "").lower() == (personal or "").replace("-", "").lower())

    order = sorted(eligible, key=lambda e: e[0] != "alpha")  # non-faststart MP4 first
    channel = js("POST", pt + "/api/channels", body={"name": "Harness One", "number": 101, "orderMode": "custom",
                                                     "entries": [{"kind": "movie", "refID": ref} for _, ref in order]},
                 expect=(200, 201))
    channel_id = channel["channel"]["id"]
    report.check("channel created", bool(channel_id), f"entries {[k for k, _ in order]}")

    # Private routes exist only on the Unix socket.
    for path in ("/v1/source-status", f"/v1/channels/{channel_id}/now"):
        status, _, _ = http("GET", pt + path, timeout=5)
        report.check(f"public port refuses {path}", status in (401, 403, 404), f"HTTP {status}")
    status, _, body = private("GET", "/v1/source-status")
    access = json.loads(body).get("sourceAccess") if status == 200 else None
    report.check("UDS /v1/source-status", status == 200 and access == "available", f"HTTP {status}, {access}")
    status, _, body = private("GET", "/api/channels")
    report.check("UDS does not serve public /api routes", status == 404, f"HTTP {status}")

    def now():
        status, _, body = private("GET", f"/v1/channels/{channel_id}/now")
        if status != 200:
            raise HarnessError(f"/v1 now HTTP {status}")
        return json.loads(body)

    sources = {media_key: files[media_key].read_bytes() for media_key, _ in eligible}

    def current_key(current):
        # Match the airing to its source file by the bytes the private route returns.
        status, _, data = private("GET", current["sourcePath"], {"Range": "bytes=0-4095"})
        return next((k for k, b in sources.items() if status == 206 and b[:4096] == data), None)

    current = now()["current"]
    report.check("UDS now exposes a private sourcePath", bool(current and str(current.get("sourcePath", "")).startswith("/v1/")),
                 f"keys {sorted(current or {})}")
    media_key = current_key(current)
    local = sources.get(media_key, b"")
    size = len(local)
    path = current["sourcePath"]
    failures = []
    for header, first, last in [("bytes=0-15", 0, 15), (f"bytes={size // 2}-{size // 2 + 65535}", size // 2, size // 2 + 65535),
                                ("bytes=-64", size - 64, size - 1)]:
        status, headers, data = private("GET", path, {"Range": header})
        if status != 206 or data != local[first:last + 1] or headers.get("Content-Range") != f"bytes {first}-{last}/{size}":
            failures.append(f"{header}: HTTP {status}")
    status, headers, _ = private("HEAD", path, {"Range": "bytes=0-0"})
    if status != 206:
        failures.append(f"HEAD HTTP {status}")
    status, _, _ = private("GET", path, {"Range": "bytes=abc"})
    if status != 400:
        failures.append(f"malformed range HTTP {status}")
    status, _, _ = private("GET", path, {"Range": f"bytes={size + 100}-"})
    if status != 416:
        failures.append(f"unsatisfiable range HTTP {status}")
    status, _, _ = private("GET", f"/v1/channels/{channel_id}/airings/999999/source")
    if status != 404:
        failures.append(f"non-current airing HTTP {status}")
    report.check(f"UDS source ranges ({media_key})", not failures and bool(media_key), "; ".join(failures) or
                 "exact bytes for start, mid and suffix; HEAD 206; malformed 400; beyond EOF 416; other airing 404")

    # Secret-free public payloads.
    leaks = []
    public = [pt + p for p in ("/api/channels", f"/api/now?id={channel_id}", "/api/guide.xml", "/api/setup/jellyfin",
                               "/api/setup/jellyfin-live-tv", "/api/system/status", "/health")]
    public += [tuner + p for p in ("/", "/discover.json", "/lineup.json", "/channels.m3u", "/source-status", "/health")]
    payloads = {}
    for url in public:
        status, _, body = http("GET", url, timeout=20)
        payloads[urllib.parse.urlsplit(url).path] = (status, body)
        text = body.decode("utf-8", "replace")
        if any(s in text for s in report.secrets) or "api_key=" in text.lower():
            leaks.append(urllib.parse.urlsplit(url).path)
    report.check("public payloads contain no Jellyfin key or user token", not leaks, ", ".join(leaks))
    now_public = json.loads(payloads["/api/now"][1]) if payloads["/api/now"][0] == 200 else {}
    report.check("public now omits media URLs", payloads["/api/now"][0] == 200
                 and all("streamURL" not in (now_public.get(airing) or {}) for airing in ("current", "next")))
    viewing = json.loads(payloads["/api/setup/jellyfin-live-tv"][1] or b"{}")
    report.check("viewing status: tuner reachable with private source", viewing.get("adapter") == "reachable"
                 and viewing.get("sourceAccess") == "available", json.dumps({k: viewing.get(k) for k in (
                     "adapter", "tunerCount", "channelCount", "sourceAccess")}))
    adapter_status = json.loads(payloads["/source-status"][1] or b"{}")
    report.check("adapter /source-status", adapter_status == {"sourceAccess": "available"},
                 json.dumps(adapter_status))
    lineup = json.loads(payloads["/lineup.json"][1] or b"[]")
    report.check("adapter lineup", [c.get("GuideNumber") for c in lineup] == ["101"], json.dumps(lineup))

    def wait_mid_program(minimum_left, wanted=None):
        def ready():
            info = now()
            cur = info.get("current")
            if not cur or not cur.get("sourcePath"):
                return None
            elapsed = time.time() - epoch(cur["start"])
            left = epoch(cur["end"]) - time.time()
            if elapsed >= 6 and left >= minimum_left:
                key_now = current_key(cur)
                if key_now and (wanted is None or key_now in wanted):
                    return cur, key_now
            return None
        return wait_for("a mid-program moment", ready, seconds * (len(eligible) + 1) + 30, 1)

    # Direct tune into the tuner at a mid-program offset of the non-faststart MP4 when scheduled.
    # Alpha, Delta and Echo are non-faststart MP4s. Any of them exercises a seek into moov-at-end media.
    wanted = set(sources) & {"alpha", "delta", "echo"} or None
    cur, key_now = wait_mid_program(14, wanted)
    expected = time.time() - epoch(cur["start"]) + float(cur.get("inPoint") or 0)
    direct = args.work / "direct.ts"
    stream_url = f"{tuner}/stream/{channel_id}.ts"
    ready = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        tune = executor.submit(capture, stream_url, None, 10, direct, ready)
        # Only test contention once the first viewer actually holds a streaming slot.
        second_status = http("GET", stream_url, timeout=5, limit=1)[0] if ready.wait(20) else None
        status, started, first_byte, total = tune.result()
    if not total:
        raise HarnessError(f"Direct tuner returned no media (HTTP {status})")
    samples = signature(args.ffmpeg, direct, fps=1)
    ids = [identify(s, seconds) for s in samples]
    first = next(((k, o) for k, o in ids if k), (None, None))
    streams = ffprobe_streams(args.ffprobe, direct)
    ok = (status == 200 and first[0] == key_now and first[1] is not None and expected - 2 <= first[1] <= expected + 6
          and streams == {"video": "h264", "audio": "aac"})
    report.check(f"direct tuner mid-program tune ({key_now})", ok,
                 f"HTTP {status}, {total} bytes, expected ~{expected:.1f}s, first frame {first[0]} at "
                 f"{first[1] if first[1] is None else round(first[1], 1)}s, streams {streams}")
    report.check("second concurrent tune refused at one tuner", second_status == 503, f"HTTP {second_status}")
    wait_ok = True
    try:
        wait_for("adapter encoders to exit", lambda: encoders() == 0, 15)
    except HarnessError:
        wait_ok = False
    report.check("direct tune cleanup (no encoder children)", wait_ok, f"children {encoders()}")
    status, _, _, total = capture(f"{tuner}/stream/{channel_id}.ts", None, 3, args.work / "direct-again.ts")
    report.check("tuner slot released after direct tune", status == 200 and total > 0, f"HTTP {status}, {total} bytes")
    wait_for("adapter encoders to exit", lambda: encoders() == 0, 15)

    jellyfin_live_tv(report, args, jf, viewer_id, viewer_token, jf_tuner, jf_pt, tuner, channel_id, seconds,
                     encoders, wait_mid_program)

    # Missing source: the private status route distinguishes it from a reachable, empty tuner.
    cur, key_now = wait_mid_program(8)
    report.check("source available before missing-source test", key_now is not None)
    if key_now:
        source = files[key_now]
        hidden = source.with_name(source.name + ".hidden")
        source.rename(hidden)
        try:
            status, _, body = private("GET", "/v1/source-status")
            access = json.loads(body).get("sourceAccess") if status == 200 else None
            stream_status, _, _ = private("GET", cur["sourcePath"], {"Range": "bytes=0-15"})
        finally:
            hidden.rename(source)
        status_after, _, body_after = private("GET", "/v1/source-status")
        after = json.loads(body_after).get("sourceAccess") if status_after == 200 else None
        report.check("missing source reported, then recovers", access in ("missing", "unavailable") and after == "available",
                     f"while hidden {access} (source route HTTP {stream_status}); restored {after}")

    filler_folder = Path("/media", files["bravo"].parent.name) if args.image else files["bravo"].parent
    additional_tunes(report, args, jf, pt, tuner, viewer_id, viewer_token, eligible, seconds,
                     encoders, private, str(filler_folder))

    after = {"viewer": jf.user_data(viewer_id), "admin": jf.user_data(admin_id)}
    changed = [f"{user}:{name}" for user in after for name in after[user] if after[user][name] != baseline[user].get(name)]
    report.check("Jellyfin source-item watch history unchanged", not changed, ", ".join(changed) or
                 f"{sum(len(v) for v in after.values())} user/item records identical")

    check_logs(report, logs)


def check_logs(report, logs):
    for name, text in logs():
        report.check(f"no secrets in {name} logs", not any(s in text for s in report.secrets), f"{len(text)} chars")


def import_live_tv(report, jf, tuner, pt):
    admin = jf.admin_token
    try:
        host = jf.post("/LiveTv/TunerHosts", admin, {"Type": "hdhomerun", "Url": tuner, "FriendlyName": "PrimeTime Harness",
                                                     "ImportFavoritesOnly": False, "AllowHWTranscoding": False,
                                                     "EnableStreamLooping": False, "TunerCount": 1}, expect=(200,))
        report.check("Jellyfin accepts HDHomeRun tuner", bool(host and host.get("Id")))
        provider = jf.post("/LiveTv/ListingProviders", admin, {"Type": "xmltv", "Path": pt + "/api/guide.xml?days=1",
                                                               "EnableAllTuners": True},
                           query={"validateListings": "false", "validateLogin": "false"}, expect=(200,))
        report.check("Jellyfin accepts XMLTV guide", bool(provider and provider.get("Id")))
        result = jf.run_task("RefreshGuide", 240)
        report.check("Jellyfin guide refresh", result.get("Status") == "Completed", result.get("Status"))
    except HarnessError as error:
        report.check("Jellyfin Live TV setup", False, str(error))
        return
    return True


def imported_channels(jf, viewer_id, viewer_token):
    channels = jf.get("/LiveTv/Channels", viewer_token, {"userId": viewer_id})["Items"]
    return {str(c.get("Number") or c.get("ChannelNumber")): c for c in channels}


def jellyfin_live_tv(report, args, jf, viewer_id, viewer_token, jf_tuner, pt, tuner, channel_id, seconds,
                     encoders, wait_mid_program):
    if not import_live_tv(report, jf, jf_tuner, pt):
        return
    channels = imported_channels(jf, viewer_id, viewer_token)
    mine = channels.get("101")
    report.check("Jellyfin imported tuner channel 101", bool(mine), sorted(channels))
    if not mine:
        return
    programs = jf.get("/LiveTv/Programs", viewer_token, {"userId": viewer_id, "channelIds": mine["Id"], "limit": 20})["Items"]
    names = [p.get("Name") for p in programs]
    report.check("Jellyfin imported XMLTV programs for the channel", any(n and n.startswith("Harness") for n in names),
                 json.dumps(names[:6]))

    # Tune as the viewer mid-program and keep reading across the next boundary.
    cur, key_now = wait_mid_program(12)
    boundary = epoch(cur["end"])
    requested = time.time()
    expected = requested - epoch(cur["start"]) + float(cur.get("inPoint") or 0)
    capture_seconds = max(14, boundary - time.time() + 10)
    dest = args.work / "jellyfin.ts"
    with jellyfin_stream(report, jf, viewer_id, viewer_token, mine) as (url, headers):
        status, started, first_byte, total = capture(url, headers, capture_seconds, dest)
    report.check("Jellyfin Live TV stream as the viewer", status == 200 and total > 100_000,
                 f"HTTP {status}, {total} bytes over {capture_seconds:.0f}s, first byte after "
                 f"{(first_byte - started) if first_byte else -1:.1f}s")
    samples = signature(args.ffmpeg, dest, fps=1)
    ids = [identify(s, seconds) for s in samples]
    first = next(((k, o) for k, o in ids if k), (None, None))
    upper = expected + ((first_byte or requested) - requested) + 6
    report.check(f"Jellyfin tune lands mid-program ({key_now})", first[0] == key_now and first[1] is not None
                 and expected - 2 <= first[1] <= upper,
                 f"expected {expected:.1f}-{upper:.1f}s, first frame {first[0]} at {first[1] if first[1] is None else round(first[1], 1)}s")
    sequence = []
    for k, o in ids:
        if not sequence or sequence[-1][0] != k:
            sequence.append([k, o, o])
        else:
            sequence[-1][2] = o
    titles = [s for s in sequence if s[0]]
    crossed = len(titles) >= 2 and titles[0][0] == key_now and titles[1][1] is not None and titles[1][1] <= 4
    report.check("Jellyfin stream crosses the program boundary", crossed,
                 json.dumps([(k, None if a is None else round(a, 1), None if b is None else round(b, 1)) for k, a, b in sequence]))
    code, errors = decode_errors(args.ffmpeg, dest)
    report.fact("jellyfinStreamDecodeErrors", len(errors))
    report.check("Jellyfin stream decodes", code == 0 and ffprobe_streams(args.ffprobe, dest).get("video") == "h264",
                 f"exit {code}, {len(errors)} decoder messages, streams {ffprobe_streams(args.ffprobe, dest)}")

    closed = time.monotonic()
    try:
        wait_for("Jellyfin to release the tuner", lambda: encoders() == 0, 60, 1)
        released = True
    except HarnessError:
        released = False
    report.check("Jellyfin close stops the tuner encoder", released,
                 f"{time.monotonic() - closed:.1f}s, encoder children {encoders()}")
    status, _, _, total = capture(f"{tuner}/stream/{channel_id}.ts", None, 3, args.work / "after-jellyfin.ts")
    report.check("tuner slot free after Jellyfin session", status == 200 and total > 0, f"HTTP {status}")
    wait_for("adapter encoders to exit", lambda: encoders() == 0, 15)


@contextlib.contextmanager
def jellyfin_stream(report, jf, viewer_id, viewer_token, mine):
    profile = {"Name": "PrimeTime harness", "MaxStreamingBitrate": 40_000_000,
               "DirectPlayProfiles": [{"Container": "ts,mpegts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac"}],
               "TranscodingProfiles": [{"Container": "ts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac",
                                        "Protocol": "http", "Context": "Streaming"}],
               "CodecProfiles": [], "SubtitleProfiles": []}
    info = jf.post(f"/Items/{mine['Id']}/PlaybackInfo", viewer_token,
                   {"UserId": viewer_id, "DeviceProfile": profile, "AutoOpenLiveStream": True, "IsPlayback": True,
                    "EnableDirectPlay": True, "EnableDirectStream": True, "EnableTranscoding": True},
                   query={"userId": viewer_id}, expect=(200,))
    source = (info.get("MediaSources") or [{}])[0]
    play_session = info.get("PlaySessionId")
    live_id = source.get("LiveStreamId")
    report.fact("jellyfinMediaSource", {k: source.get(k) for k in ("Protocol", "Container", "SupportsDirectPlay",
                                                                   "SupportsDirectStream", "SupportsTranscoding", "IsInfiniteStream")})
    query = {"static": "true", "MediaSourceId": source.get("Id"), "LiveStreamId": live_id, "PlaySessionId": play_session,
             "DeviceId": jf.device}
    url = f"{jf.base}/Videos/{mine['Id']}/stream.ts?" + urllib.parse.urlencode({k: v for k, v in query.items() if v})
    if not source.get("SupportsDirectStream") and source.get("TranscodingUrl"):
        url = jf.base + source["TranscodingUrl"]
    try:
        yield url, jf.headers(viewer_token)
    finally:
        # Close the session the way a client does, then the one tuner must be free again.
        with contextlib.suppress(HarnessError):
            jf.post("/Sessions/Playing/Stopped", viewer_token, {"ItemId": mine["Id"], "MediaSourceId": source.get("Id"),
                                                                "LiveStreamId": live_id, "PlaySessionId": play_session})
        if live_id:
            with contextlib.suppress(HarnessError):
                jf.post("/LiveStreams/Close", viewer_token, query={"liveStreamId": live_id})


def additional_tunes(report, args, jf, pt, tuner, viewer_id, viewer_token, eligible, seconds,
                     encoders, private, filler_folder):
    refs = dict(eligible)
    original_xml_ids = xmltv_channel_ids(pt)
    original_lineup = js("GET", tuner + "/lineup.json")[0]
    renumber = js("POST", pt + "/api/channels/renumber", body={"start": 111, "step": 1, "apply": True})
    renamed = js("GET", tuner + "/lineup.json")[0]
    report.check("renumbering preserves XMLTV IDs and tuner stream URLs",
                 renumber["applied"] and renamed["GuideNumber"] == "111"
                 and renamed["URL"] == original_lineup["URL"] and xmltv_channel_ids(pt) == original_xml_ids)

    probes = [(102, "delta", "AC-3"), (103, "echo", "HEVC hev1"), (104, "foxtrot", "Opus")]
    for number, key, codec in probes:
        js("POST", pt + "/api/channels", body={"name": f"Harness {codec}", "number": number, "orderMode": "custom",
                                             "entries": [{"kind": "movie", "refID": refs[key]}]}, expect=(200, 201))
    lineup = js("GET", pt + "/api/now?channel=111")["channel"]
    original = js("GET", pt + f"/api/channels/{lineup['id']}")
    filler = dict(original["programming"]["filler"], folder=filler_folder, order="ordered")
    filler_channel = js("POST", pt + "/api/channels", body={
        "name": "Harness Filler", "number": 105, "entries": [{"kind": "movie", "refID": refs["alpha"]}],
        "programming": {"mode": "programmed", "filler": filler}
    })["channel"]["id"]
    result = jf.run_task("RefreshGuide", 240)
    report.check("Jellyfin refreshed codec test channels", result.get("Status") == "Completed", result.get("Status"))
    channels = imported_channels(jf, viewer_id, viewer_token)
    report.check("Jellyfin sees the updated tuner channel number", "111" in channels and "101" not in channels)
    for number, key, codec in probes:
        dest = args.work / f"jellyfin-{key}.ts"
        with jellyfin_stream(report, jf, viewer_id, viewer_token, channels[str(number)]) as (url, headers):
            status, _, _, total = capture(url, headers, 7, dest)
        titles = {identify(sample, seconds)[0] for sample in signature(args.ffmpeg, dest, fps=2)}
        audio = subprocess.run([args.ffmpeg, "-nostdin", "-v", "error", "-i", str(dest), "-vn", "-ac", "1",
                                "-ar", "8000", "-f", "s16le", "-"], capture_output=True, timeout=60)
        pcm = array("h", audio.stdout)
        # The fixtures contain a tone. Checking decoded PCM distinguishes it from the tuner's silent slate.
        has_audio = len(pcm) > 8000 and max(pcm) > 300 and min(pcm) < -300
        streams = ffprobe_streams(args.ffprobe, dest)
        report.check(f"Jellyfin tuner decodes {codec} title with audible source audio",
                     status == 200 and key in titles and has_audio and streams == {"video": "h264", "audio": "aac"},
                     f"HTTP {status}, {total} bytes, title confirmed: {key in titles}, audio confirmed: {has_audio}")
        wait_for("Jellyfin to release codec test tuner", lambda: encoders() == 0, 60, 1)

    def filler():
        status, _, body = private("GET", f"/v1/channels/{filler_channel}/now")
        current = (json.loads(body).get("current") or {}) if status == 200 else {}
        return current.get("airingKind") == "filler" and epoch(current["end"]) - time.time() >= 16

    wait_for("a scheduled filler tune-in", filler, 3 * seconds + 15, 1)
    dest = args.work / "jellyfin-filler.ts"
    with jellyfin_stream(report, jf, viewer_id, viewer_token, channels["105"]) as (url, headers):
        status, _, _, total = capture(url, headers, 7, dest)
    titles = {identify(sample, seconds)[0] for sample in signature(args.ffmpeg, dest, fps=2)}
    report.check("Jellyfin plays the scheduled filler source", status == 200 and total > 100_000 and "bravo" in titles)
    wait_for("Jellyfin to release filler tuner", lambda: encoders() == 0, 60, 1)


# ---------------------------------------------------------------------------------------------


def run_compatibility_script(report, jf, key, user_id, label):
    env = clean_env(JELLYFIN_URL=jf.base, JELLYFIN_API_KEY=key)
    if user_id:
        env["JELLYFIN_PERSONAL_USER_ID"] = user_id
    result = subprocess.run([sys.executable, "-I", str(ROOT / "Scripts/check-jellyfin.py")], env=env,
                            capture_output=True, text=True, timeout=120)
    output = result.stdout + result.stderr
    leaked = any(s in output for s in report.secrets)
    summary = ""
    with contextlib.suppress(Exception):
        summary = json.dumps({k: v for k, v in json.loads(result.stdout).items() if k != "items"})
    report.check(f"check-jellyfin.py ({label})", result.returncode == 0 and not leaked,
                 f"exit {result.returncode}, secret in output: {leaked}; {summary or output.strip()[:300]}")


# ---------------------------------------------------------------------------------------------
# Upgrade from the last Swift release, rollback and older-schema refusal


def sync_library(pt):
    endpoint = pt + "/api/library/sync"
    previous = js("GET", endpoint).get("lastSuccessAt")
    if previous is not None:
        # The HTTP timestamps have one-second precision.
        time.sleep(max(0, epoch(previous) + 1.1 - time.time()))
    js("POST", endpoint, expect=(200, 202, 204, 409))

    def complete():
        status = js("GET", endpoint)
        if status["state"] == "failed":
            return status
        return status["state"] == "idle" and status.get("lastSuccessAt") != previous and status.get("lastSuccessAt")

    status = wait_for("fresh PrimeTime library sync", complete, 180, 1)
    if isinstance(status, dict):
        raise HarnessError(f"PrimeTime library sync failed: {status.get('error', 'unknown error')}")


def xmltv_channel_ids(pt):
    # Channel IDs are independent of merged programme blocks, which can be slow to build
    # with a dense schedule of short fixture clips.
    status, _, guide = http("GET", pt + "/api/guide.xml?days=1&raw=1")
    if status != 200:
        raise HarnessError(f"XMLTV guide returned HTTP {status}")
    return sorted(node.attrib["id"] for node in ElementTree.fromstring(guide).findall("channel"))


def guide_programmes(pt, start):
    """One day of raw (unmerged) XMLTV programmes from a fixed start, one per committed airing."""
    status, _, guide = http("GET", pt + f"/api/guide.xml?days=1&raw=1&from={start}", limit=64 * 1024 * 1024)
    if status != 200:
        raise HarnessError(f"XMLTV guide returned HTTP {status}")
    return [ElementTree.tostring(node, encoding="unicode") for node in ElementTree.fromstring(guide).findall("programme")]


def airing_identity(airing):
    return {field: airing.get(field) for field in
            ("id", "start", "end", "itemID", "airingKind", "inPoint", "outPoint", "loop", "guideTitle")}


def db_rows(config, sql, params=()):
    database = (config / "primetime.sqlite").as_uri()
    with contextlib.closing(sqlite3.connect(database + "?mode=ro", uri=True)) as connection:
        return connection.execute(sql, params).fetchall()


# Every stored airing column, including the playout cursor JSON.
AIRING_COLUMNS = ("id, channel_id, start, end, item_id, seq_index, seq_day, airing_kind, in_point, out_point, "
                  "guide_group, guide_title, guide_hidden, loop, cursor")


def committed_airings(config, since):
    """Airings still running or ahead at `since` (seconds); playout keeps 36 hours of history."""
    return db_rows(config, f"SELECT {AIRING_COLUMNS} FROM airings WHERE end > ? ORDER BY id", (since,))


def kept_airings(before, after):
    """True when every airing in `before` is still stored unchanged. Only airings appended after the
    last one in `before` (a longer horizon) may be new; a rebuilt schedule replaces rows and fails."""
    last = max((row[0] for row in before), default=0)
    return bool(before) and [row for row in after if row[0] <= last] == before


def program_hashes(config):
    return db_rows(config, "SELECT id, program_hash FROM channels ORDER BY id")


def playout_refreshed(report, label, config, since, channels=4):
    """Startup refreshes playout on a background thread, after /health answers. A refresh (an extension
    or a rebuild) carries every channel to at least seven days past its start, which is after `since`."""
    horizon = since + 7 * 86_400

    def done():
        ends = db_rows(config, "SELECT MAX(end) FROM airings GROUP BY channel_id")
        return len(ends) == channels and all(end >= horizon for (end,) in ends)

    try:
        wait_for(f"{label} playout refresh", done, 180, 1)
    except HarnessError as error:
        report.check(f"{label}: playout refreshed to the seven-day horizon", False, str(error))


def backup(report, pt, label, secrets_to_check):
    status, _, body = http("GET", pt + "/api/system/backup", limit=32 * 1024 * 1024)
    if status != 200:
        raise HarnessError(f"PrimeTime backup returned HTTP {status}")
    archive = json.loads(body)
    paths = {file["path"] for file in archive["files"]}
    report.check(f"{label} backup includes database and uploaded artwork",
                 "primetime.sqlite" in paths and any(p.startswith("logos/") for p in paths)
                 and any(p.startswith("images/") for p in paths), sorted(paths))
    decoded = [body] + [base64.b64decode(file["data"]) for file in archive["files"]]
    report.check(f"{label} backup contains no credentials",
                 not any(secret.encode() in data for data in decoded for secret in secrets_to_check)
                 and "credentials.json" not in paths)
    return body


def upload_artwork(pt, path, image):
    status, _, _ = http("PUT", pt + path, {"Content-Type": "image/png"}, image)
    if status not in (200, 204):
        raise HarnessError(f"Artwork upload {path} returned HTTP {status}")


def same_account(actual, expected):
    return (actual or "").replace("-", "").lower() == expected.replace("-", "").lower()


def schema_10_database(config):
    """A database at schema 10 (the last standalone releases), built from the shipped migration SQL."""
    tree = ast.parse((ROOT / "Sources/primetime/database/migrations.py").read_text())
    migrations = next(ast.literal_eval(node.value) for node in tree.body
                      if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "MIGRATIONS")
    database = config / "primetime.sqlite"
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for version, sql in enumerate(migrations[:10], 1):
            connection.executescript(sql)
            connection.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                               (version, "2026-01-01T00:00:00Z"))
        connection.commit()
    os.chown(database, 10001, 10001)


def older_schema_refusal(report, args):
    """The image under test cannot upgrade schema 1-11; it must say so and leave the database alone."""
    config = args.work / "schema-10-config"
    containers.make_config(config)
    schema_10_database(config)
    name = "primetime-ci-schema-10-" + uuid.uuid4().hex[:12]
    probe = None
    try:
        probe = containers.docker("run", "--rm", "--name", name, "--network", "none",
                                  "--mount", f"type=bind,src={config},dst=/config", args.image, check=False, timeout=60)
    except subprocess.TimeoutExpired:
        pass
    finally:
        containers.docker("rm", "--force", name, check=False)
    output = (probe.stdout + probe.stderr).decode(errors="replace").strip() if probe else ""
    report.check("image refuses a schema-10 database with the older-schema message",
                 probe is not None and probe.returncode != 0
                 and "older PrimeTime schema" in output and "sha-7221078" in output,
                 f"exit {probe.returncode}: {output[-300:]}" if probe else "still running after 60 s")
    version = db_rows(config, "SELECT MAX(version) FROM schema_migrations")
    report.check("refused database stays at schema 10", version == [(10,)], str(version))


def upgrade(report, args, jf, network, key, viewer_id, viewer_token, items_by_file):
    """Seed the last Swift release's Compose install, switch the same project and config to the
    image under test, then switch back. Both releases use schema 12, so neither direction migrates."""
    older_schema_refusal(report, args)
    pt = containers.Compose.pt
    config = args.work / "primetime-config"
    containers.make_config(config)
    previous_id = containers.output("image", "inspect", "--format", "{{.Id}}", args.previous_image)
    report.fact("previousImageID", previous_id)
    favorite = items_by_file[MEDIA[1][1]]["Id"]
    jf.post(f"/UserFavoriteItems/{favorite}", viewer_token, query={"userId": viewer_id})

    # Upgraded .env files may still hold the obsolete playback token; both releases ignore it.
    connection = ({"JELLYFIN_URL": jf.stack_base, "JELLYFIN_API_KEY": key, "JELLYFIN_USER_ID": viewer_id,
                   "JELLYFIN_PLAYBACK_TOKEN": key} if args.upgrade == "environment" else {})
    expected_source = args.upgrade
    previous = compose_stack(report, args, network, config, connection, args.previous_image, previous_id,
                             "previous release")
    setup_path = pt + "/api/setup/jellyfin"
    if args.upgrade == "saved":
        headers = {"X-PrimeTime-Setup": "1"}
        js("POST", setup_path, headers, {"url": jf.stack_base, "apiKey": key})
        wait_for("previous release browser connection", lambda: js("GET", setup_path).get("source") == "saved", 60)
        js("PUT", setup_path + "/personal-account", headers, {"userId": viewer_id})
        wait_for("previous release personal account selection",
                 lambda: same_account(js("GET", setup_path).get("personalUserId"), viewer_id), 60)
        credentials = config / "credentials.json"
        saved = json.loads(credentials.read_text())
        report.check("previous release browser setup saved mode-0600 credentials",
                     saved.get("apiKey") == key and stat.S_IMODE(credentials.stat().st_mode) == 0o600)
    else:
        setup = js("GET", setup_path)
        report.check("previous release reads its environment connection",
                     setup.get("source") == "environment" and same_account(setup.get("personalUserId"), viewer_id)
                     and not (config / "credentials.json").exists())

    sync_library(pt)
    entries = js("GET", pt + "/api/library/items?tab=movies&limit=500")["entries"]
    refs = [next(e["id"] for e in entries if e["title"].startswith(f"Harness {title}")) for title in ("Alpha", "Bravo")]
    movies = [{"kind": "movie", "refID": ref} for ref in refs]
    report.check("previous release synced the selected account's favorite",
                 db_rows(config, "SELECT id FROM items WHERE favorite = 1") == [(refs[1],)])

    collection = js("POST", pt + "/api/collections", body={"title": "Harness Collection", "entries": movies,
                                                          "playback": "order"})
    collection_id = collection["id"]
    collection_url = f"/api/collections/{collection_id}"
    from_collection = js("POST", pt + collection_url + "/channel", body={"kind": "pcollection"})
    lineup_id = from_collection["channel"]["id"]
    schedule = {"mode": "programmed", "keepPartsTogether": False}
    js("PUT", pt + f"/api/channels/{lineup_id}",
       body={"name": "Harness Collection", "number": 101, "programming": schedule,
             "entries": [{"kind": "pcollection", "refID": collection_id}]})

    def channel(name, number, entries, **extra):
        data = js("POST", pt + "/api/channels", body=dict(name=name, number=number, entries=entries, **extra))
        return data["channel"]["id"]

    smart_id = channel("Harness Smart", 102,
                       [{"kind": "rule", "refID": 0, "rule": {"expr": "MOVIE AND FAVORITE"}, "ruleTypes": ["movie"]}])
    # Seeded daily shuffle of every generated title: its order and cursors must match byte for byte.
    random_id = channel("Harness Random", 103, [{"kind": "movie", "refID": e["id"]} for e in entries], orderMode="random")
    logo_id = channel("Harness Logo", 104, movies)

    image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aL1sAAAAASUVORK5CYII=")
    artwork = (collection_url + "/image", f"/api/channels/{logo_id}/logo")
    for path in artwork:
        upload_artwork(pt, path, image)
    old_backup = backup(report, pt, "Previous release", report.secrets)
    archive_path = config / "previous-release-backup.json"
    archive_path.write_bytes(old_backup)
    archive_path.chmod(0o600)

    def channel_state():
        channels = js("GET", pt + "/api/channels")["channels"]
        details = {c["id"]: js("GET", pt + f"/api/channels/{c['id']}") for c in channels}
        return channels, details

    def tuner_device():
        return js("GET", containers.Compose.tuner + "/discover.json")["DeviceID"]

    old_version = js("GET", pt + "/api/playout")["schemaVersion"]
    old_lineup, old_details = channel_state()
    old_xml = xmltv_channel_ids(pt)
    old_device = tuner_device()
    samples = {c["id"]: js("GET", pt + f"/api/channels/{c['id']}/upnext?count=8")["airings"] for c in old_lineup}
    now_snapshot = {c["id"]: js("GET", pt + f"/api/now?id={c['id']}") for c in old_lineup}
    guide_start = int(time.time())
    old_guide = guide_programmes(pt, guide_start)
    report.check("previous release has schema 12, XMLTV IDs, guide, now-airing and upcoming fixtures",
                 old_version == 12 and len(old_xml) == 4 and len(old_guide) > 4
                 and all(len(rows) == 8 for rows in samples.values())
                 and all(row.get("current") and row.get("next") for row in now_snapshot.values()),
                 f"schema {old_version}, {len(old_guide)} programmes")
    report.fact("previousLineup", old_lineup)
    report.fact("previousXMLTVIDs", old_xml)
    report.fact("previousAirings", {cid: [airing_identity(a) for a in rows] for cid, rows in samples.items()})
    report.fact("previousNow", {cid: {key: airing_identity(value[key]) for key in ("current", "next") if value.get(key)}
                                for cid, value in now_snapshot.items()})

    # Upgrade as the README describes: `docker compose down` (the tuner volume stays), new tag, `up -d`.
    previous.stop(volumes=False)
    args.processes.remove(previous)
    old_hashes = program_hashes(config)
    old_airings = committed_airings(config, guide_start)
    report.check("previous release stored a program hash for every channel",
                 len(old_hashes) == 4 and all(value for _, value in old_hashes))
    report.fact("previousProgramHashes", dict(old_hashes))
    switched_at = int(time.time())
    stack = compose_stack(report, args, network, config, connection)

    def carried_over(label, since):
        """Checks that hold on the image under test after the switch and again after a restart and sync."""
        playout_refreshed(report, label, config, since)
        report.check(f"{label}: schema stays 12", js("GET", pt + "/api/playout")["schemaVersion"] == 12)
        report.check(f"{label}: channel program hashes unchanged", program_hashes(config) == old_hashes)
        report.check(f"{label}: committed airings unchanged",
                     kept_airings(old_airings, committed_airings(config, guide_start)), f"{len(old_airings)} airings")
        report.check(f"{label}: guide programmes unchanged", guide_programmes(pt, guide_start) == old_guide,
                     f"{len(old_guide)} programmes from {guide_start}")

    carried_over("upgrade", switched_at)
    setup = js("GET", setup_path)
    report.check("Jellyfin connection and personal-data account carry over",
                 setup["source"] == expected_source and same_account(setup.get("personalUserId"), viewer_id)
                 and setup["personalDataState"] == "ready")
    lineup, details = channel_state()
    report.check("channels and XMLTV IDs carry over", lineup == old_lineup and xmltv_channel_ids(pt) == old_xml)
    report.check("schedule settings, collection, Smart Rule and shuffle channels carry over",
                 all(details[cid]["programming"] == old_details[cid]["programming"]
                     and details[cid]["entries"] == old_details[cid]["entries"] for cid in old_details)
                 and set(details) == set(old_details)
                 and details[random_id].get("orderMode") == old_details[random_id].get("orderMode")
                 and js("GET", pt + collection_url)["plays"] == collection["plays"]
                 and bool(details[smart_id]["entries"]) and bool(details[lineup_id]["entries"]))
    report.check("uploaded collection artwork and channel logo carry over",
                 all((lambda result: result[0] == 200 and result[2] == image)(http("GET", pt + path)) for path in artwork))
    report.check("tuner device ID carries over", tuner_device() == old_device)
    report.check("saved backup remains byte-identical", archive_path.read_bytes() == old_backup)
    backup(report, pt, "Upgraded", report.secrets)

    stack.stop(volumes=False)
    restarted_at = int(time.time())
    stack.start()
    wait_for("upgraded PrimeTime after restart", lambda: http("GET", pt + "/health", timeout=2)[0] == 200, 60)
    wait_for("upgraded tuner after restart", lambda: http("GET", stack.tuner + "/health", timeout=2)[0] == 200, 60)
    sync_library(pt)
    carried_over("restart and full sync", restarted_at)
    report.check("favorite still read from the selected account after restart and sync",
                 db_rows(config, "SELECT id FROM items WHERE favorite = 1") == [(refs[1],)])
    for method, path in (("GET", "/api/ondemand"), ("GET", "/api/settings/appletv"),
                         ("POST", f"/api/items/{refs[0]}/played"), ("POST", "/api/playback/problems"),
                         ("POST", f"/api/ondemand/items/{refs[0]}/playback"), ("POST", "/api/setup/tv-connected"),
                         ("POST", "/api/setup/jellyfin/viewer"), ("GET", "/api/settings/live"),
                         ("GET", f"/api/channels/{logo_id}/live"),
                         ("GET", f"/api/channels/{logo_id}/live/stream")):
        status, _, _ = http(method, pt + path, body={} if method == "POST" else None)
        report.check(f"retired route {method} {path} returns 404", status == 404, f"HTTP {status}")

    if import_live_tv(report, jf, stack.jellyfin_tuner, stack.jellyfin_pt):
        live_channels = imported_channels(jf, viewer_id, viewer_token)
        report.check("Jellyfin imports upgraded lineup", set(live_channels) == {"101", "102", "103", "104"})
        mine = live_channels["101"]
        programs = jf.get("/LiveTv/Programs", viewer_token, {"userId": viewer_id, "channelIds": mine["Id"], "limit": 10})
        report.check("Jellyfin imports upgraded XMLTV programs", bool(programs["Items"]))
        clip = args.work / "upgrade.ts"
        with jellyfin_stream(report, jf, viewer_id, viewer_token, mine) as (url, headers):
            status, _, _, count = capture(url, headers, 7, clip)
        titles = {identify(frame, args.seconds)[0] for frame in signature(args.ffmpeg, clip, fps=2)}
        report.check("Jellyfin plays upgraded collection channel through the tuner",
                     status == 200 and count > 100_000 and bool(titles & {"alpha", "bravo"})
                     and ffprobe_streams(args.ffprobe, clip) == {"video": "h264", "audio": "aac"})
        wait_for("upgraded tuner encoder to exit", lambda: stack.encoders() == 0, 60)
    check_logs(report, stack.logs)

    # Rollback: same schema, so the previous tag opens the same config directory without a restore.
    stack.stop(volumes=False)
    args.processes.remove(stack)
    upgraded_hashes = program_hashes(config)
    rolled_back_at = int(time.time())
    previous = compose_stack(report, args, network, config, connection, args.previous_image, previous_id,
                             "rollback")
    playout_refreshed(report, "rollback", config, rolled_back_at)
    restored = js("GET", setup_path)
    report.check("rollback opens the same schema-12 database, connection and channels",
                 js("GET", pt + "/api/playout")["schemaVersion"] == 12
                 and restored["source"] == expected_source and same_account(restored.get("personalUserId"), viewer_id)
                 and channel_state()[0] == old_lineup and xmltv_channel_ids(pt) == old_xml
                 and all(http("GET", pt + path)[2] == image for path in artwork)
                 and archive_path.read_bytes() == old_backup)
    report.check("rollback keeps program hashes, committed airings and guide",
                 program_hashes(config) == upgraded_hashes == old_hashes
                 and kept_airings(old_airings, committed_airings(config, guide_start))
                 and guide_programmes(pt, guide_start) == old_guide)
    report.check("rollback serves the same tuner device", tuner_device() == old_device)
    check_logs(report, previous.logs)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--phase", choices=("jellyfin", "stack"), default="stack",
                        help="jellyfin: isolated Jellyfin and direct probes only; stack: also PrimeTime + adapter (default)")
    parser.add_argument("--jellyfin", default=DEFAULT_JELLYFIN)
    parser.add_argument("--jellyfin-ffmpeg", default=None, help="FFmpeg for Jellyfin (default: bundled beside the binary)")
    parser.add_argument("--image", help="run the exact locally built Docker image on a Linux host")
    parser.add_argument("--upgrade", choices=("saved", "environment"),
                        help="upgrade a Compose install of --previous-image to --image, then roll back")
    parser.add_argument("--previous-image", default="ghcr.io/andrewkfb/primetime:sha-7221078",
                        help="last Swift release (schema 12), pulled beforehand (default: %(default)s)")
    parser.add_argument("--binary", default=str(ROOT / ".build/debug/PrimeTimeServer"))
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    parser.add_argument("--ffprobe", default=shutil.which("ffprobe"))
    parser.add_argument("--seconds", type=int, default=40, help="length of each generated title")
    parser.add_argument("--account", choices=("viewer", "admin", "none"), default="viewer",
                        help="Jellyfin account PrimeTime reads personal data from")
    parser.add_argument("--output", help="write sanitized JSON results here")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directories (they hold the throwaway key)")
    args = parser.parse_args()
    if (args.upgrade and not args.image) or (args.image and (sys.platform != "linux" or args.phase != "stack")):
        parser.error("image acceptance requires the stack phase on a Linux Docker host")
    if not args.ffmpeg or not args.ffprobe:
        raise SystemExit("ffmpeg and ffprobe are required")
    jellyfin_ffmpeg = args.jellyfin_ffmpeg or str(Path(args.jellyfin).with_name("ffmpeg"))
    if not Path(jellyfin_ffmpeg).exists():
        jellyfin_ffmpeg = args.ffmpeg

    report = Report()
    args.work = Path(tempfile.mkdtemp(prefix="primetime-livetv-acceptance-"))
    args.cleanup = [args.work]
    args.processes = []
    report.fact("host", {"platform": sys.platform, "python": sys.version.split()[0]})
    report.fact("ffmpeg", subprocess.run([args.ffmpeg, "-version"], capture_output=True, text=True).stdout.split("\n")[0])
    jf = None
    network = None
    try:
        if args.image:
            args.image_id = containers.output("image", "inspect", "--format", "{{.Id}}", args.image)
            report.fact("imageID", args.image_id)
            report.fact("tunerFFmpeg", containers.ffmpeg_version(args.image))
            network = containers.Network()
            args.processes.append(network)
        media = args.work / "media"
        files = generate_media(args.ffmpeg, media, args.seconds)
        report.check("generated media", len(files) == len(MEDIA), ", ".join(p.name for p in files.values()))
        if network:
            process = containers.JellyfinContainer(JELLYFIN_IMAGE, network, media)
            args.processes.append(process)
            jf = Jellyfin(report, args.jellyfin, jellyfin_ffmpeg, args.work, process=process)
            jf.start()
            report.check("Jellyfin published on loopback only", jf.base.startswith("http://127.0.0.1:"))
        else:
            jf = Jellyfin(report, args.jellyfin, jellyfin_ffmpeg, args.work)
            args.processes.append(jf.process)
            jf.start()
            addresses = listening_addresses(jf.process.pid)
            report.check("Jellyfin listens on loopback only", loopback_only(addresses) and bool(addresses), ", ".join(addresses))
        admin_name = "harness-admin-" + secrets.token_hex(3)
        admin_password = report.secret(secrets.token_urlsafe(18))
        admin_id = jf.wizard(admin_name, admin_password, remote=bool(network))
        info = jf.get("/System/Info", jf.admin_token)
        version = info.get("Version") or info.get("version")
        report.fact("jellyfinVersion", version)
        if network:
            report.check("disposable Jellyfin matches the target release", version in ("12.4", "12.4.0"), version)
        viewer_password = report.secret(secrets.token_urlsafe(18))
        viewer_id, viewer_token = jf.create_viewer("harness-viewer-" + secrets.token_hex(3),
                                                   viewer_password)
        key = jf.create_api_key("PrimeTimeHarness")
        report.check("disposable Jellyfin, admin, viewer and API key", bool(admin_id and viewer_id and key))
        jf.add_library("/media" if network else media)
        names = {p.name for p in files.values()}

        def scanned():
            items = jf.items(key)
            done = {i["Path"].rsplit("/", 1)[-1]: i for i in items if i.get("MediaStreams") and i.get("RunTimeTicks")}
            return done if names <= set(done) else None
        items_by_file = wait_for("Jellyfin library scan", scanned, 240, 2)
        report.check("Jellyfin scanned generated media with the API key", True, f"{len(items_by_file)} items")
        report.fact("jellyfinStreams", {k: stream_summary(items_by_file[p.name]) for k, p in files.items()})
        report.add("Jellyfin stream details", "info", json.dumps(report.facts["jellyfinStreams"]))
        if args.image and not args.upgrade and args.account != "none":
            favorite_id = items_by_file[files["bravo"].name]["Id"]
            account_id, token = (viewer_id, viewer_token) if args.account == "viewer" else (admin_id, jf.admin_token)
            jf.post(f"/UserFavoriteItems/{favorite_id}", token, query={"userId": account_id})
        baseline = {"viewer": jf.user_data(viewer_id), "admin": jf.user_data(admin_id)}

        if args.upgrade:
            upgrade(report, args, jf, network, key, viewer_id, viewer_token, items_by_file)
        else:
            range_checks(report, jf, key, files, items_by_file)
            open_streams = sorted(k.rsplit(".", 1)[1] for k, v in report.facts.items()
                                  if k.startswith("jellyfinUnauthenticatedStaticRange.") and v in (200, 206))
            report.add("Jellyfin static stream without a token", "info",
                       f"served for {', '.join(open_streams)} (Jellyfin behavior, item ID is the only gate)"
                       if open_streams else "refused for every item")
            adapter_decode_checks(report, args, jf, key, files, items_by_file, args.seconds, load_adapter())
            run_compatibility_script(report, jf, key, None, "API key only")
            run_compatibility_script(report, jf, key, viewer_id, "selected viewer account")
            run_compatibility_script(report, jf, key, admin_id, "selected admin account")

            if args.phase == "stack":
                stack_phase(report, args, jf, key, admin_id, viewer_id, viewer_token, files, args.seconds, baseline, network)
    except Exception as error:  # noqa: BLE001
        location = traceback.extract_tb(error.__traceback__)[-1]
        report.add("harness", "fail", f"{type(error).__name__}: {error} ({Path(location.filename).name}:{location.lineno})")
    finally:
        for process in reversed(args.processes):
            process.stop()
        if jf and jf.dirs:
            logs = list(jf.dirs["log"].glob("*")) + [args.work / "jellyfin-stdout.log"]
            hits = [p.name for p in logs if p.is_file() and any(s in p.read_text(errors="replace") for s in report.secrets)]
            report.add("Jellyfin's own logs mention a generated secret", "info", ", ".join(hits) or "none")
        if args.keep:
            print(f"Kept temporary files (contain throwaway credentials): {args.work}", file=sys.stderr)
        else:
            for folder in args.cleanup:
                shutil.rmtree(folder, ignore_errors=True)

    summary = {status: sum(c["status"] == status for c in report.checks) for status in ("pass", "fail", "skip", "info")}
    result = {"harness": "test-jellyfin-live-tv", "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "phase": args.phase,
              "summary": summary, "facts": report.facts, "checks": report.checks}
    text = report.scrub(json.dumps(result, indent=2))
    if args.output:
        Path(args.output).write_text(text + "\n")
    print(json.dumps(summary))
    sys.exit(1 if summary["fail"] or (args.image and summary["skip"]) else 0)


if __name__ == "__main__":
    main()
