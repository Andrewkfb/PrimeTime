#!/usr/bin/env python3
"""Disposable local acceptance harness for the Jellyfin Live TV tuner (2026-12-04 overhaul).

Everything runs on loopback with new temporary directories and generated media:

1. ``jellyfin`` phase: start an isolated Jellyfin (fresh data/config/cache/log dirs, loopback-only
   network.xml), complete the wizard with a generated admin, create a generated non-admin viewer
   and a throwaway API key, scan generated media, and check API-key-only static byte ranges for
   MP4 (faststart and not), MKV, AC-3/Opus audio and HEVC tagged hev1. The adapter's own FFmpeg
   arguments then decode a mid-file seek of each format through a loopback auth proxy.
2. ``stack`` phase (needs a PrimeTime build with ``PRIMETIME_TUNER_SOCKET``): start the Swift
   server and the Python adapter with a temporary Unix socket, sync, create a channel, check the
   private ``/v1`` routes (UDS only), source status, secret-free public payloads, a direct
   mid-program tune, one-tuner refusal and slot release, then add the HDHomeRun tuner and XMLTV
   guide to Jellyfin, play the channel as the viewer across a program boundary, close it, check
   slot cleanup, missing-source status and that source-item watch history did not change.

No existing Jellyfin, NAS or credential is read. Generated secrets never reach stdout or the
results file; every reported string is scrubbed. Temporary directories (which contain the
throwaway key) are deleted unless ``--keep`` is given.
"""
import argparse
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
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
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
    def __init__(self, report, binary, ffmpeg, work):
        self.report = report
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.device = "primetime-harness-" + uuid.uuid4().hex[:12]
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
        self.admin_token = None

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
        info = wait_for("Jellyfin startup", ready, 180, 1)
        self.report.fact("jellyfinVersion", info.get("Version"))
        # The wizard may still be initialising its first user right after the port opens.
        wait_for("Jellyfin wizard", lambda: http("GET", self.base + "/Startup/User", self.headers(), timeout=5)[0] == 200, 60, 1)
        return info

    def wizard(self, admin_name, admin_password):
        self.post("/Startup/Configuration", None, {"UICulture": "en-US", "MetadataCountryCode": "US",
                                                   "PreferredMetadataLanguage": "en"})
        self.post("/Startup/User", None, {"Name": admin_name, "Password": admin_password})
        with contextlib.suppress(HarnessError):
            self.post("/Startup/RemoteAccess", None, {"EnableRemoteAccess": False, "EnableAutomaticPortMapping": False})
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
            clip = adapter.Clip(source, offset, 4.0, private=False)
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


def stack_phase(report, args, jf, key, admin_id, viewer_id, viewer_token, files, items_by_file, seconds, baseline):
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
    personal = {"viewer": viewer_id, "admin": admin_id, "none": None}[args.account]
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
    # Personal-data account wiring.
    setup = js("GET", pt + "/api/setup/jellyfin")
    report.fact("primetimeSetupKeys", sorted(setup))

    order = sorted(eligible, key=lambda e: e[0] != "alpha")  # non-faststart MP4 first
    channel = js("POST", pt + "/api/channels", body={"name": "Harness One", "number": 101, "orderMode": "custom",
                                                     "entries": [{"kind": "movie", "refID": ref} for _, ref in order]},
                 expect=(200, 201))
    channel_id = channel["channel"]["id"]
    report.check("channel created", bool(channel_id), f"entries {[k for k, _ in order]}")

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

    # Private routes exist only on the Unix socket.
    for path in ("/v1/source-status", f"/v1/channels/{channel_id}/now"):
        status, _, _ = http("GET", pt + path, timeout=5)
        report.check(f"public port refuses {path}", status in (401, 403, 404), f"HTTP {status}")
    status, _, body = uds(socket_path, "GET", "/v1/source-status")
    access = json.loads(body).get("sourceAccess") if status == 200 else None
    report.check("UDS /v1/source-status", status == 200 and access == "available", f"HTTP {status}, {access}")
    status, _, body = uds(socket_path, "GET", "/api/channels")
    report.check("UDS does not serve public /api routes", status == 404, f"HTTP {status}")

    def now():
        status, _, body = uds(socket_path, "GET", f"/v1/channels/{channel_id}/now")
        if status != 200:
            raise HarnessError(f"/v1 now HTTP {status}")
        return json.loads(body)

    sources = {media_key: files[media_key].read_bytes() for media_key, _ in eligible}

    def current_key(current):
        # Match the airing to its source file by the bytes the private route returns.
        status, _, data = uds(socket_path, "GET", current["sourcePath"], {"Range": "bytes=0-4095"})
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
        status, headers, data = uds(socket_path, "GET", path, {"Range": header})
        if status != 206 or data != local[first:last + 1] or headers.get("Content-Range") != f"bytes {first}-{last}/{size}":
            failures.append(f"{header}: HTTP {status}")
    status, headers, _ = uds(socket_path, "HEAD", path, {"Range": "bytes=0-0"})
    if status != 206:
        failures.append(f"HEAD HTTP {status}")
    status, _, _ = uds(socket_path, "GET", path, {"Range": "bytes=abc"})
    if status != 400:
        failures.append(f"malformed range HTTP {status}")
    status, _, _ = uds(socket_path, "GET", path, {"Range": f"bytes={size + 100}-"})
    if status != 416:
        failures.append(f"unsatisfiable range HTTP {status}")
    status, _, _ = uds(socket_path, "GET", f"/v1/channels/{channel_id}/airings/999999/source")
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
            key_now = current_key(cur)
            if elapsed >= 6 and left >= minimum_left and (wanted is None or key_now == wanted):
                return cur, key_now
            return None
        return wait_for("a mid-program moment", ready, seconds * (len(eligible) + 1) + 30, 1)

    # Direct tune into the tuner at a mid-program offset of the non-faststart MP4 when scheduled.
    wanted = "alpha" if "alpha" in sources else None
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
        wait_for("adapter encoders to exit", lambda: child_count(adapter_proc.pid) == 0, 15)
    except HarnessError:
        wait_ok = False
    report.check("direct tune cleanup (no encoder children)", wait_ok, f"children {child_count(adapter_proc.pid)}")
    status, _, _, total = capture(f"{tuner}/stream/{channel_id}.ts", None, 3, args.work / "direct-again.ts")
    report.check("tuner slot released after direct tune", status == 200 and total > 0, f"HTTP {status}, {total} bytes")
    wait_for("adapter encoders to exit", lambda: child_count(adapter_proc.pid) == 0, 15)

    jellyfin_live_tv(report, args, jf, viewer_id, viewer_token, tuner, pt, channel_id, now, current_key, seconds,
                     adapter_proc, wait_mid_program)

    # Missing source: the private status route distinguishes it from a reachable, empty tuner.
    cur = now().get("current") or {}
    key_now = current_key(cur) if cur.get("sourcePath") else None
    if key_now:
        source = files[key_now]
        hidden = source.with_name(source.name + ".hidden")
        source.rename(hidden)
        try:
            status, _, body = uds(socket_path, "GET", "/v1/source-status")
            access = json.loads(body).get("sourceAccess") if status == 200 else None
            stream_status, _, _ = uds(socket_path, "GET", cur["sourcePath"], {"Range": "bytes=0-15"})
        finally:
            hidden.rename(source)
        status_after, _, body_after = uds(socket_path, "GET", "/v1/source-status")
        after = json.loads(body_after).get("sourceAccess") if status_after == 200 else None
        report.check("missing source reported, then recovers", access in ("missing", "unavailable") and after == "available",
                     f"while hidden {access} (source route HTTP {stream_status}); restored {after}")

    after = {"viewer": jf.user_data(viewer_id), "admin": jf.user_data(admin_id)}
    changed = [f"{user}:{name}" for user in after for name in after[user] if after[user][name] != baseline[user].get(name)]
    report.check("Jellyfin source-item watch history unchanged", not changed, ", ".join(changed) or
                 f"{sum(len(v) for v in after.values())} user/item records identical")

    # Logs written by PrimeTime and the adapter during the run.
    for log in [args.work / "primetime.log", args.work / "adapter.log", *config_dir.rglob("*.jsonl")]:
        text = log.read_text(errors="replace") if log.exists() else ""
        report.check(f"no secrets in {log.name}", not any(s in text for s in report.secrets), f"{len(text)} chars")


def jellyfin_live_tv(report, args, jf, viewer_id, viewer_token, tuner, pt, channel_id, now, current_key, seconds,
                     adapter_proc, wait_mid_program):
    admin = jf.admin_token
    try:
        host = jf.post("/LiveTv/TunerHosts", admin, {"Type": "hdhomerun", "Url": tuner, "FriendlyName": "PrimeTime Harness",
                                                     "ImportFavoritesOnly": False, "AllowHWTranscoding": False,
                                                     "EnableStreamLooping": False, "TunerCount": 1}, expect=(200,))
        report.check("Jellyfin accepts HDHomeRun tuner", bool(host and host.get("Id")))
        provider = jf.post("/LiveTv/ListingProviders", admin, {"Type": "xmltv", "Path": pt + "/api/guide.xml",
                                                               "EnableAllTuners": True},
                           query={"validateListings": "false", "validateLogin": "false"}, expect=(200,))
        report.check("Jellyfin accepts XMLTV guide", bool(provider and provider.get("Id")))
        result = jf.run_task("RefreshGuide", 240)
        report.check("Jellyfin guide refresh", result.get("Status") == "Completed", result.get("Status"))
    except HarnessError as error:
        report.check("Jellyfin Live TV setup", False, str(error))
        return
    channels = jf.get("/LiveTv/Channels", viewer_token, {"userId": viewer_id})["Items"]
    mine = next((c for c in channels if str(c.get("Number") or c.get("ChannelNumber")) == "101"), None)
    report.check("Jellyfin imported tuner channel 101", bool(mine), json.dumps([(c.get("Number"), c.get("Name")) for c in channels]))
    if not mine:
        return
    programs = jf.get("/LiveTv/Programs", viewer_token, {"userId": viewer_id, "channelIds": mine["Id"], "limit": 20})["Items"]
    names = [p.get("Name") for p in programs]
    report.check("Jellyfin imported XMLTV programs for the channel", any(n and n.startswith("Harness") for n in names),
                 json.dumps(names[:6]))

    # Tune as the viewer mid-program and keep reading across the next boundary.
    cur, key_now = wait_mid_program(12)
    boundary = epoch(cur["end"])
    play_session = None
    profile = {"Name": "PrimeTime harness", "MaxStreamingBitrate": 40_000_000,
               "DirectPlayProfiles": [{"Container": "ts,mpegts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac"}],
               "TranscodingProfiles": [{"Container": "ts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac",
                                        "Protocol": "http", "Context": "Streaming"}],
               "CodecProfiles": [], "SubtitleProfiles": []}
    requested = time.time()
    expected = requested - epoch(cur["start"]) + float(cur.get("inPoint") or 0)
    try:
        info = jf.post(f"/Items/{mine['Id']}/PlaybackInfo", viewer_token,
                       {"UserId": viewer_id, "DeviceProfile": profile, "AutoOpenLiveStream": True, "IsPlayback": True,
                        "EnableDirectPlay": True, "EnableDirectStream": True, "EnableTranscoding": True},
                       query={"userId": viewer_id}, expect=(200,))
    except HarnessError as error:
        report.check("Jellyfin PlaybackInfo for the channel", False, str(error))
        return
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
    capture_seconds = max(14, boundary - time.time() + 10)
    dest = args.work / "jellyfin.ts"
    status, started, first_byte, total = capture(url, jf.headers(viewer_token), capture_seconds, dest)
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

    # Close the session the way a client does, then the one tuner must be free again.
    with contextlib.suppress(HarnessError):
        jf.post("/Sessions/Playing/Stopped", viewer_token, {"ItemId": mine["Id"], "MediaSourceId": source.get("Id"),
                                                            "LiveStreamId": live_id, "PlaySessionId": play_session})
    if live_id:
        with contextlib.suppress(HarnessError):
            jf.post("/LiveStreams/Close", viewer_token, query={"liveStreamId": live_id})
    closed = time.monotonic()
    try:
        wait_for("Jellyfin to release the tuner", lambda: child_count(adapter_proc.pid) == 0, 60, 1)
        released = True
    except HarnessError:
        released = False
    report.check("Jellyfin close stops the tuner encoder", released,
                 f"{time.monotonic() - closed:.1f}s, encoder children {child_count(adapter_proc.pid)}")
    status, _, _, total = capture(f"{tuner}/stream/{channel_id}.ts", None, 3, args.work / "after-jellyfin.ts")
    report.check("tuner slot free after Jellyfin session", status == 200 and total > 0, f"HTTP {status}")
    wait_for("adapter encoders to exit", lambda: child_count(adapter_proc.pid) == 0, 15)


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--phase", choices=("jellyfin", "stack"), default="stack",
                        help="jellyfin: isolated Jellyfin and direct probes only; stack: also PrimeTime + adapter (default)")
    parser.add_argument("--jellyfin", default=DEFAULT_JELLYFIN)
    parser.add_argument("--jellyfin-ffmpeg", default=None, help="FFmpeg for Jellyfin (default: bundled beside the binary)")
    parser.add_argument("--binary", default=str(ROOT / ".build/debug/PrimeTimeServer"))
    parser.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    parser.add_argument("--ffprobe", default=shutil.which("ffprobe"))
    parser.add_argument("--seconds", type=int, default=40, help="length of each generated title")
    parser.add_argument("--account", choices=("viewer", "admin", "none"), default="viewer",
                        help="Jellyfin account PrimeTime reads personal data from")
    parser.add_argument("--output", help="write sanitized JSON results here")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directories (they hold the throwaway key)")
    args = parser.parse_args()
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
    try:
        media = args.work / "media"
        files = generate_media(args.ffmpeg, media, args.seconds)
        report.check("generated media", len(files) == len(MEDIA), ", ".join(p.name for p in files.values()))
        jf = Jellyfin(report, args.jellyfin, jellyfin_ffmpeg, args.work)
        args.processes.append(jf.process)
        jf.start()
        addresses = listening_addresses(jf.process.pid)
        report.check("Jellyfin listens on loopback only", loopback_only(addresses) and bool(addresses), ", ".join(addresses))
        admin_name = "harness-admin-" + secrets.token_hex(3)
        admin_password = report.secret(secrets.token_urlsafe(18))
        admin_id = jf.wizard(admin_name, admin_password)
        viewer_id, viewer_token = jf.create_viewer("harness-viewer-" + secrets.token_hex(3),
                                                   report.secret(secrets.token_urlsafe(18)))
        key = jf.create_api_key("PrimeTimeHarness")
        report.check("disposable Jellyfin, admin, viewer and API key", bool(admin_id and viewer_id and key))
        jf.add_library(media)
        names = {p.name for p in files.values()}

        def scanned():
            items = jf.items(key)
            done = {i["Path"].rsplit("/", 1)[-1]: i for i in items if i.get("MediaStreams") and i.get("RunTimeTicks")}
            return done if names <= set(done) else None
        items_by_file = wait_for("Jellyfin library scan", scanned, 240, 2)
        report.check("Jellyfin scanned generated media with the API key", True, f"{len(items_by_file)} items")
        report.fact("jellyfinStreams", {k: stream_summary(items_by_file[p.name]) for k, p in files.items()})
        report.add("Jellyfin stream details", "info", json.dumps(report.facts["jellyfinStreams"]))
        baseline = {"viewer": jf.user_data(viewer_id), "admin": jf.user_data(admin_id)}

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
            stack_phase(report, args, jf, key, admin_id, viewer_id, viewer_token, files, items_by_file, args.seconds, baseline)
    except Exception as error:  # noqa: BLE001
        report.add("harness", "fail", f"{type(error).__name__}: {error}")
    finally:
        for process in reversed(args.processes):
            process.stop()
        if jf:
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
    sys.exit(1 if summary["fail"] else 0)


if __name__ == "__main__":
    main()
