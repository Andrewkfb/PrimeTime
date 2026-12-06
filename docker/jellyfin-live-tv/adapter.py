"""Jellyfin tuner. PrimeTime resolves the schedule and serves source bytes over a private socket."""
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urljoin
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError
import contextlib
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import socket
import subprocess
import threading
import time
import uuid


class Unavailable(Exception):
    """Always sanitized at the HTTP/log boundary."""


def http_url(value, base=False):
    p = urlsplit(value)
    if (p.scheme not in ("http", "https") or not p.hostname or p.username or p.password
            or any(ord(c) < 32 for c in value) or p.fragment
            or (base and (p.query or p.path not in ("", "/")))):
        raise ValueError("Expected an HTTP(S) URL without credentials; base URLs must use the root path")
    return value.rstrip("/") if base else value


@dataclass(frozen=True)
class Config:
    upstream: str
    public: str
    guide: str
    tuners: int = 1
    port: int = 8091
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    tuner_socket: str | None = None

    @classmethod
    def environment(cls):
        upstream = http_url(os.environ.get("PRIMETIME_URL", "http://primetime:8090"), True)
        public = http_url(os.environ["LIVETV_PUBLIC_URL"], True)
        guide = http_url(os.environ["PRIMETIME_PUBLIC_URL"], True) + "/api/guide.xml"
        tuners = int(os.environ.get("LIVETV_TUNERS", "1"))
        port = int(os.environ.get("LIVETV_PORT", "8091"))
        if not 1 <= tuners <= 4 or not 1 <= port <= 65535:
            raise ValueError("Invalid tuner count or port")
        tuner_socket = os.environ.get("PRIMETIME_TUNER_SOCKET") or None
        if tuner_socket and (not os.path.isabs(tuner_socket) or "\0" in tuner_socket or len(os.fsencode(tuner_socket)) >= 104):
            raise ValueError("Invalid tuner socket path")
        return cls(upstream, public, guide, tuners, port, tuner_socket=tuner_socket)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_url(url, headers=None, method="GET"):
    # Never forward a playback token to a redirected origin or an environment proxy.
    http_url(url)
    return build_opener(ProxyHandler({}), NoRedirect()).open(Request(url, headers=headers or {}, method=method), timeout=8)


class UnixHTTPConnection(HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


@contextlib.contextmanager
def open_socket(path, resource, headers=None, method="GET", timeout=8):
    with contextlib.closing(UnixHTTPConnection(path, timeout)) as connection:
        connection.request(method, resource, headers=headers or {})
        with connection.getresponse() as response:
            yield response


class API:
    def __init__(self, base, tuner_socket=None):
        self.base = base
        self.tuner_socket = tuner_socket

    def get(self, path, private=False, timeout=8):
        request = open_socket(self.tuner_socket, path, timeout=timeout) if private else open_url(self.base + path)
        with request as response:
            if response.status != 200:
                raise HTTPError("", response.status, "PrimeTime request failed", None, None)
            data = response.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise Unavailable()
        return json.loads(data)

    def channels(self):
        return self.get("/api/channels")["channels"]

    def now(self, channel):
        if self.tuner_socket:
            return self.get(f"/v1/channels/{channel}/now", private=True)
        return self.get(f"/api/now?id={channel}")

    def live(self, channel):
        if self.tuner_socket:
            return self.get(f"/v1/channels/{channel}/live", private=True)["url"]
        return self.get(f"/api/channels/{channel}/live/stream")["url"]


def epoch(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


@dataclass
class Clip:
    url: str | None
    offset: float
    duration: float
    live: bool = False
    private: bool = False


def select_clip(now, at, live_url=None):
    """Mirror Airing.mediaOffset, including trimmed/looping filler and explicit gaps."""
    current = now.get("current")
    if not current or not epoch(current["start"]) <= at < epoch(current["end"]):
        following = now.get("next")
        duration = min(5, max(.05, epoch(following["start"]) - at)) if following else 5
        return Clip(None, 0, duration)
    duration = min(30, epoch(current["end"]) - at)
    if current.get("airingKind") == "live":
        return Clip(live_url, 0, duration if live_url else min(5, duration), live=True)
    source_path = current.get("sourcePath")
    source = source_path or current.get("streamURL")
    if current.get("airingKind") == "offAir" or not source:
        return Clip(None, 0, min(5, duration))
    start = float(current.get("inPoint") or 0)
    end = current.get("outPoint")
    elapsed = at - epoch(current["start"])
    if current.get("loop") and end is not None and end > start:
        elapsed %= end - start
    offset = start + elapsed
    if end is not None:
        duration = min(duration, end - offset)
    if duration <= 0:
        return Clip(None, 0, min(5, epoch(current["end"]) - at))
    return Clip(source, offset, duration, private=bool(source_path))


class SourceRegistry:
    """Loopback-only capabilities keep upstream credentials out of subprocess argv.

    Each clip owns its registry entries, including rewritten HLS children. Cleanup
    removes them together. No endpoint accepts a caller-supplied upstream URL.
    """
    def __init__(self, tuner_socket=None):
        self.lock = threading.Lock()
        self.entries = {}
        self.owners = set()
        self.base = ""
        self.tuner_socket = tuner_socket

    def begin(self, owner):
        with self.lock:
            self.owners.add(owner)

    def add(self, url, owner, private=False):
        if private:
            if not self.tuner_socket or not re.fullmatch(r"/v1/channels/[1-9][0-9]*/airings/[1-9][0-9]*/source", url):
                raise Unavailable()
        else:
            http_url(url)
        with self.lock:
            if owner not in self.owners:
                raise Unavailable()
            for key, entry in self.entries.items():
                if entry == (url, owner, private):
                    return self.base + key
            if sum(entry[1] == owner for entry in self.entries.values()) >= 2048:
                raise Unavailable()
            suffix = os.path.splitext(urlsplit(url).path)[1].lower()
            key = "/" + uuid.uuid4().hex + (suffix if suffix in (".ts", ".m3u8", ".mp4", ".aac", ".key", ".m4s") else "")
            self.entries[key] = (url, owner, private)
            return self.base + key

    def get(self, path):
        with self.lock:
            return self.entries.get(path)

    def remove(self, owner):
        with self.lock:
            self.owners.discard(owner)
            self.entries = {key: entry for key, entry in self.entries.items() if entry[1] != owner}

    def playlist(self, data, url, owner):
        lines = []
        for line in data.decode("utf-8-sig").splitlines():
            if line and not line.startswith("#"):
                line = self.add(urljoin(url, line), owner)
            else:
                line = re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + self.add(urljoin(url, m[1]), owner) + '"', line)
            lines.append(line)
        return ("\n".join(lines) + "\n").encode()


class QuietHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def reply(self, code, body, content_type="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


class SourceHandler(QuietHandler):
    def do_GET(self):
        self.serve_source()

    def do_HEAD(self):
        self.serve_source(head=True)

    def serve_source(self, head=False):
        registry = self.server.registry
        entry = registry.get(self.path)
        if entry is None:
            self.source_headers(404, {"Content-Length": "0"})
            return
        url, owner, private = entry
        headers = {}
        if self.headers.get("Range"):
            headers["Range"] = self.headers["Range"]
        started = False
        try:
            method = "HEAD" if head else "GET"
            request = (open_socket(registry.tuner_socket, url, headers, method) if private
                       else contextlib.closing(open_url(url, headers, method)))
            with request as response:
                if response.status not in (200, 206):
                    self.source_error(response.status, response.headers)
                    return
                content_type = response.headers.get("Content-Type", "")
                if not private and not head and ("mpegurl" in content_type.lower() or urlsplit(url).path.endswith(".m3u8")):
                    data = response.read(1024 * 1024 + 1)
                    if len(data) > 1024 * 1024:
                        raise Unavailable()
                    playlist = registry.playlist(data, url, owner)
                    started = True
                    self.reply(200, playlist, "application/vnd.apple.mpegurl")
                    return
                started = True
                self.source_headers(response.status, response.headers)
                while not head and (data := response.read(64 * 1024)):
                    self.wfile.write(data)
        except HTTPError as error:
            with error:
                self.source_error(error.code, error.headers)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            self.close_connection = True
            if not started:
                with contextlib.suppress(OSError):
                    self.source_error(502, {})

    def source_headers(self, status, headers):
        self.close_connection = True
        self.send_response(status)
        for key in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if headers.get(key):
                self.send_header(key, headers[key])
        self.send_header("Connection", "close")
        self.end_headers()

    def source_error(self, status, headers):
        safe_headers = {"Content-Length": "0"}
        if status == 416 and headers.get("Content-Range"):
            safe_headers["Content-Range"] = headers["Content-Range"]
        self.source_headers(status if status in (404, 416) else 502, safe_headers)


class TransportStream:
    """Preserve TS continuity counters and track timestamps across encoder restarts.

    Every clip has identical H.264/AAC output, PAT/PMT/PIDs and starts with an IDR.
    FFmpeg offsets PTS/DTS/PCR onto this session's monotonically increasing clock.
    """
    def __init__(self):
        self.pending = b""
        self.counters = {}
        self.last_pts = 0

    @property
    def next_timestamp(self):
        return self.last_pts / 90000 + .05

    def feed(self, data):
        data = self.pending + data
        size = len(data) // 188 * 188
        self.pending = data[size:]
        result = bytearray(data[:size])
        for i in range(0, size, 188):
            if result[i] != 0x47:
                raise Unavailable()
            pid = ((result[i + 1] & 31) << 8) | result[i + 2]
            payload = bool(result[i + 3] & 0x10)
            previous = self.counters.get(pid, -1)
            counter = (previous + int(payload)) & 15
            self.counters[pid] = counter
            result[i + 3] = (result[i + 3] & 0xF0) | counter
            p = i + 4
            if result[i + 3] & 0x20:
                p += 1 + result[p]
            if (payload and result[i + 1] & 0x40 and p + 14 <= i + 188
                    and result[p:p + 3] == b"\x00\x00\x01" and result[p + 7] & 0x80):
                b = result[p + 9:p + 14]
                pts = ((b[0] >> 1 & 7) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)
                # Unwrap MPEG's 33-bit clock for sessions longer than 26.5 hours.
                pts += (self.last_pts // (1 << 33)) * (1 << 33)
                if pts + (1 << 32) < self.last_pts:
                    pts += 1 << 33
                self.last_pts = max(self.last_pts, pts)
        return bytes(result)


def ffmpeg_args(config, clip, source, audio, timestamp):
    args = [config.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
            "-filter_threads", "1"]
    if source:
        args += ["-re", "-rw_timeout", "8000000", "-protocol_whitelist", "http,tcp,crypto"]
        if not clip.live:
            args += ["-ss", str(clip.offset)]
        args += ["-i", source]
    else:
        args += ["-re", "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30"]
    if not source or not audio:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    args += ["-map", "0:v:0", "-map", "0:a:0" if source and audio else "1:a:0",
             "-t", str(clip.duration), "-vf",
             "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30",
             "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
             "-b:v", "2500k", "-maxrate", "2500k", "-bufsize", "5000k", "-g", "60", "-keyint_min", "60",
             "-sc_threshold", "0", "-bf", "0", "-threads", "2", "-c:a", "aac", "-b:a", "128k",
             "-ar", "48000", "-ac", "2", "-af", "aresample=async=1:first_pts=0",
             "-mpegts_flags", "+resend_headers", "-mpegts_copyts", "1", "-muxdelay", "0",
             "-output_ts_offset", str(timestamp), "-f", "mpegts", "pipe:1"]
    return args


def stop_process(process):
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            process.wait()


class Adapter:
    def __init__(self, config):
        self.config = config
        self.api = API(config.upstream, config.tuner_socket)
        self.slots = threading.BoundedSemaphore(config.tuners)
        self.stop = threading.Event()
        self.process_lock = threading.Lock()
        self.processes = set()
        self.registry = SourceRegistry(config.tuner_socket)
        self.source_probe_lock = threading.Lock()
        self.source_probe = ("unchecked", float("-inf"))
        self.sources = Server(("127.0.0.1", 0), SourceHandler)
        self.sources.registry = self.registry
        self.registry.base = f"http://127.0.0.1:{self.sources.server_port}"
        self.source_thread = threading.Thread(target=self.sources.serve_forever, daemon=True)
        self.source_thread.start()

    def close(self):
        self.stop.set()
        with self.process_lock:
            processes = list(self.processes)
        for process in processes:
            stop_process(process)
        self.sources.shutdown()
        self.sources.server_close()

    @contextlib.contextmanager
    def process(self, args):
        with self.process_lock:
            if self.stop.is_set():
                raise Unavailable()
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            self.processes.add(process)
        try:
            yield process
        finally:
            stop_process(process)
            process.stdout.close()
            with self.process_lock:
                self.processes.discard(process)

    def discovery(self):
        c = self.config
        return {"FriendlyName": "PrimeTime", "Manufacturer": "PrimeTime", "ModelNumber": "HDHR-PrimeTime",
                "FirmwareName": "primetime", "FirmwareVersion": "20261117", "TunerCount": c.tuners,
                "DeviceID": hashlib.sha256(c.public.encode()).hexdigest()[:8].upper(),
                "DeviceAuth": "primetime", "BaseURL": c.public, "LineupURL": c.public + "/lineup.json"}

    def lineup(self):
        return [{"GuideNumber": str(c["number"]), "GuideName": c["name"],
                 "VideoCodec": "H264", "AudioCodec": "AAC", "HD": 1, "Favorite": int(c.get("favorite", False)),
                 "URL": f'{self.config.public}/stream/{c["id"]}.ts'} for c in self.api.channels()]

    def playlist(self):
        lines = [f'#EXTM3U url-tvg="{self.config.guide}"']
        for c in self.api.channels():
            name = c["name"].replace('"', "'").replace("\n", " ").replace("\r", " ")
            lines += [f'#EXTINF:-1 tvg-id="primetime.{c["id"]}" tvg-chno="{c["number"]}" tvg-name="{name}",{name}',
                      f'{self.config.public}/stream/{c["id"]}.ts']
        return ("\n".join(lines) + "\n").encode()

    def clip(self, channel):
        now = self.api.now(channel)
        live_url = None
        if (now.get("current") or {}).get("airingKind") == "live":
            try:
                live_url = self.api.live(channel)
            except Exception:
                # A creator removed between these reads is not a deleted channel.
                # Retry the authoritative now endpoint after a short slate.
                pass
        return select_clip(now, time.time(), live_url)

    def source_status(self):
        if not self.config.tuner_socket:
            return {"sourceMode": "legacy", "sourceAccess": "unchecked"}
        # Multiple open settings pages share the same bounded probe.
        if self.source_probe_lock.acquire(blocking=False):
            try:
                access, checked_at = self.source_probe
                if time.monotonic() - checked_at >= 15:
                    try:
                        access = self.api.get("/v1/source-status", private=True, timeout=2)["sourceAccess"]
                        if access not in ("unchecked", "available", "missing", "unavailable"):
                            access = "unavailable"
                    except Exception:
                        access = "unavailable"
                    self.source_probe = (access, time.monotonic())
            finally:
                self.source_probe_lock.release()
        return {"sourceMode": "private", "sourceAccess": self.source_probe[0]}

    def has_audio(self, source):
        with self.process([self.config.ffprobe, "-v", "error", "-rw_timeout", "8000000",
                           "-protocol_whitelist", "http,tcp,crypto", "-select_streams", "a:0",
                           "-show_entries", "stream=index", "-of", "json", source]) as process:
            output, _ = process.communicate(timeout=10)
            if process.returncode != 0:
                raise Unavailable()
            return bool(json.loads(output).get("streams"))

    def encode(self, clip, timeline, connection):
        owner = uuid.uuid4().hex
        self.registry.begin(owner)
        try:
            started = time.monotonic()
            source = self.registry.add(clip.url, owner, clip.private) if clip.url else None
            audio = self.has_audio(source) if source else False
            # A slow source probe must not play the old tune-in coordinate or overrun
            # the selected trim/loop/program boundary. The next iteration reselects.
            preparation = time.monotonic() - started
            clip.duration -= preparation
            if clip.duration < .05:
                return
            if source and not clip.live:
                clip.offset += preparation
            with self.process(ffmpeg_args(self.config, clip, source, audio, timeline.next_timestamp)) as process:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ, "media")
                    selector.register(connection, selectors.EVENT_READ, "client")
                    last_data = time.monotonic()
                    deadline = last_data + clip.duration + 20
                    while not self.stop.is_set():
                        if time.monotonic() - last_data > 12 or time.monotonic() > deadline:
                            raise Unavailable()
                        for key, _ in selector.select(.5):
                            if key.data == "client":
                                # No request body/pipelining is valid during a tuner stream.
                                raise BrokenPipeError()
                            data = os.read(process.stdout.fileno(), 188 * 128)
                            if not data:
                                if process.wait(timeout=2) != 0:
                                    raise Unavailable()
                                return
                            last_data = time.monotonic()
                            packets = timeline.feed(data)
                            if packets:
                                yield packets
        finally:
            # A killed encoder can leave a partial packet. Never attach it to the
            # next encoder's PAT; only complete packets advance continuity state.
            timeline.pending = b""
            self.registry.remove(owner)

    def stream(self, channel, connection):
        timeline = TransportStream()
        while not self.stop.is_set():
            try:
                clip = self.clip(channel)
            except HTTPError as error:
                if error.code == 404:
                    return  # Channel deleted while watching.
                clip = Clip(None, 0, 5)
            except Exception:
                clip = Clip(None, 0, 5)
            if clip.duration < .05:
                self.stop.wait(.05)
                continue
            try:
                yield from self.encode(clip, timeline, connection)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return
            except Exception:
                # Missing/rejected media is a slate and bounded retry, never a busy loop.
                # Do not mark watched or missing: the adapter cannot infer viewer intent.
                yield from self.encode(Clip(None, 0, 5), timeline, connection)


class Handler(QuietHandler):
    def do_GET(self):
        adapter = self.server.adapter
        path = urlsplit(self.path).path
        try:
            if path == "/health":
                self.reply(200, {"status": "ok", "adapter": "jellyfin-live-tv",
                                 "sourceMode": "private" if adapter.config.tuner_socket else "legacy"})
            elif path == "/source-status":
                self.reply(200, adapter.source_status())
            elif path == "/discover.json":
                self.reply(200, adapter.discovery())
            elif path == "/lineup_status.json":
                self.reply(200, {"ScanInProgress": 0, "ScanPossible": 0, "Source": "Cable", "SourceList": ["Cable"]})
            elif path == "/lineup.json":
                self.reply(200, adapter.lineup())
            elif path == "/channels.m3u":
                self.reply(200, adapter.playlist(), "audio/x-mpegurl; charset=utf-8")
            elif path == "/":
                self.reply(200, {"tuner": adapter.config.public, "xmltv": adapter.config.guide,
                                 "playlist": adapter.config.public + "/channels.m3u"})
            elif match := re.fullmatch(r"/stream/([1-9][0-9]*)\.ts", path):
                self.tune(adapter, int(match[1]))
            else:
                self.reply(404, {"error": "Not found"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            if not self.close_connection:
                self.reply(503, {"error": "PrimeTime is unavailable"})

    def tune(self, adapter, channel):
        if not adapter.slots.acquire(blocking=False):
            self.reply(503, {"error": "All tuners are in use"})
            return
        try:
            try:
                adapter.api.now(channel)
            except HTTPError as error:
                if error.code == 404:
                    self.reply(404, {"error": "Channel not found"})
                    return
                raise
            stream = adapter.stream(channel, self.connection)
            try:
                # Fail before sending 200 if even the fallback encoder cannot start.
                first = next(stream, None)
                if not first:
                    self.reply(503, {"error": "Stream unavailable"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                self.wfile.write(first)
                for data in stream:
                    self.wfile.write(data)
            finally:
                stream.close()
        finally:
            adapter.slots.release()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *_):
        # Python tracebacks / request strings can contain upstream credentials.
        pass


def main():
    try:
        config = Config.environment()
        for executable in (config.ffmpeg, config.ffprobe):
            if not shutil.which(executable):
                raise ValueError("FFmpeg and ffprobe are required")
        adapter = Adapter(config)
        server = Server(("0.0.0.0", config.port), Handler)
        server.adapter = adapter
    except Exception:
        raise SystemExit("Live TV adapter configuration failed. Check URLs, ports and FFmpeg installation.") from None

    def shutdown(*_):
        adapter.stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever()
    finally:
        adapter.close()
        server.server_close()


if __name__ == "__main__":
    main()
