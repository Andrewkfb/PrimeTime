"""Contract and real FFmpeg integration tests; fixtures never contact a real provider."""
import contextlib
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("adapter", ROOT / "docker/jellyfin-live-tv/adapter.py")
adapter = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = adapter
spec.loader.exec_module(adapter)


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def airing(start=100, end=200, **kwargs):
    return dict(start=iso(start), end=iso(end), streamURL="http://media/item?api_key=fixture", **kwargs)


class SelectionTests(unittest.TestCase):
    def test_offsets_trims_loops_and_gaps(self):
        clip = adapter.select_clip({"current": airing(inPoint=12, outPoint=60)}, 130)
        self.assertEqual((clip.offset, clip.duration), (42, 18))
        clip = adapter.select_clip({"current": airing(inPoint=12, outPoint=22, loop=True)}, 135)
        self.assertEqual((clip.offset, clip.duration), (17, 5))
        clip = adapter.select_clip({"next": airing(start=104)}, 100)
        self.assertEqual((clip.url, clip.duration), (None, 4))
        self.assertIsNone(adapter.select_clip({"current": airing(airingKind="offAir")}, 110).url)
        self.assertEqual(adapter.select_clip({"current": airing(end=113)}, 110).duration, 3)
        self.assertIsNone(adapter.select_clip({"current": airing(end=113)}, 113).url)

    def test_live_and_missing_token(self):
        self.assertEqual(adapter.select_clip({"current": airing(airingKind="live")}, 110, "http://live/video").url,
                         "http://live/video")
        a = airing()
        del a["streamURL"]
        self.assertIsNone(adapter.select_clip({"current": a}, 110).url)

    def test_existing_server_now_contract(self):
        now = json.loads((ROOT / "Tests/Contracts/now.json").read_text())
        self.assertIsNone(adapter.select_clip(now, adapter.epoch(now["current"]["start"]) + 5).url)
        now["current"]["streamURL"] = "http://fixture/media"
        clip = adapter.select_clip(now, adapter.epoch(now["current"]["start"]) + 5)
        self.assertEqual(clip.offset, (now["current"].get("inPoint") or 0) + 5)

    def test_invalid_origins(self):
        for value in ("file:///tmp/media", "http://a:secret@server", "http://server\n/x", "http://server/#x"):
            with self.assertRaises(ValueError):
                adapter.http_url(value)
        with self.assertRaises(ValueError):
            adapter.http_url("http://server/prefix", True)

    def test_hls_credentials_stay_behind_loopback_capabilities(self):
        registry = adapter.SourceRegistry()
        registry.base = "http://127.0.0.1:4444"
        registry.begin("owner")
        body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key?token=private"\nsegment.ts?token=private\n'
        result = registry.playlist(body, "https://media.example/live/index.m3u8", "owner")
        self.assertNotIn(b"private", result)
        self.assertNotIn(b"media.example", result)
        self.assertEqual(len(registry.entries), 2)
        self.assertTrue(all(entry[0].startswith("https://media.example/live/") for entry in registry.entries.values()))
        registry.remove("owner")
        self.assertEqual(registry.entries, {})
        with self.assertRaises(adapter.Unavailable):
            registry.add("http://media.example/late-child.ts", "owner")

    def test_packet_framing_and_continuity(self):
        packet = b"\x47\x01\x00\x10" + bytes(184)
        stream = adapter.TransportStream()
        self.assertEqual(stream.feed(packet[:50]), b"")
        data = stream.feed(packet[50:] + packet)
        self.assertEqual((data[3] & 15, data[191] & 15), (0, 1))
        self.assertEqual(stream.feed(packet)[3] & 15, 2)


class Fixture(adapter.QuietHandler):
    def do_GET(self):
        state = self.server.state
        if self.path == "/api/channels":
            self.reply(200, {"channels": [{"id": 7, "number": 12, "name": 'Test "TV"'}]})
        elif self.path.startswith("/api/now?id="):
            if self.path != "/api/now?id=7":
                self.reply(404, {})
                return
            state["reads"] += 1
            elapsed = time.time() - state["start"]
            # Short boundaries exercise red media -> off-air -> blue silent media.
            if elapsed < 3:
                current = airing(state["start"], state["start"] + 3)
                current["streamURL"] = state["base"] + "/red.mp4?api_key=fixture-secret"
            elif elapsed < 4:
                current = airing(state["start"] + 3, state["start"] + 4, airingKind="offAir")
            else:
                current = airing(state["start"] + 4, state["start"] + 60, inPoint=1, outPoint=5, loop=True)
                current["streamURL"] = state["base"] + "/blue.mp4?api_key=fixture-secret"
            self.reply(200, {"channel": {"id": 7}, "current": current})
        elif self.path.startswith(("/red.mp4?", "/blue.mp4?")):
            state["media_reads"] += 1
            self.media((state["directory"] / self.path.split("?")[0][1:]).read_bytes())
        elif self.path == "/redirect?api_key=fixture-secret":
            self.send_response(302)
            self.send_header("Location", state["base"] + "/stolen")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/stolen":
            state["stolen"] = True
            self.reply(200, {})
        elif self.path == "/live/index.m3u8":
            self.reply(200, b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key?secret=fixture"\nsegment.ts?secret=fixture\n',
                       "application/vnd.apple.mpegurl")
        elif self.path == "/live/segment.ts?secret=fixture":
            self.reply(200, b"fixture-media", "video/mp2t")
        else:
            self.reply(404, {})

    def media(self, data):
        start, end, code = 0, len(data) - 1, 200
        if requested := self.headers.get("Range"):
            bounds = requested.removeprefix("bytes=").split("-")
            start = int(bounds[0])
            end = min(end, int(bounds[1])) if bounds[1] else end
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data[start:end + 1])


class PrivateSourceFixture(Fixture):
    source_path = "/v1/channels/7/airings/9/source"

    def do_GET(self):
        if self.path == "/v1/channels/7/now":
            start = self.server.started
            self.reply(200, {"current": {"start": iso(start), "end": iso(start + 12), "sourcePath": self.source_path}})
        elif self.path == self.source_path:
            self.server.ranges.append(self.headers.get("Range"))
            self.media(self.server.video)
        else:
            self.reply(404, {})


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fixture = adapter.Server(("127.0.0.1", 0), Fixture)
        self.fixture.state = {"base": f"http://127.0.0.1:{self.fixture.server_port}", "reads": 0,
                              "media_reads": 0, "start": time.time(), "directory": Path(self.temp.name)}
        threading.Thread(target=self.fixture.serve_forever, daemon=True).start()
        self.server = adapter.Server(("127.0.0.1", 0), adapter.Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.app = adapter.Adapter(adapter.Config(self.fixture.state["base"], self.base,
                                                  self.fixture.state["base"] + "/api/guide.xml"))
        self.server.adapter = self.app
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.close()
        for server in (self.server, self.fixture):
            server.shutdown()
            server.server_close()
        self.temp.cleanup()

    def get(self, path):
        with urlopen(self.base + path, timeout=30) as response:
            return response.read()

    def test_discovery_lineup_m3u_and_missing_channel(self):
        discovery = json.loads(self.get("/discover.json"))
        self.assertEqual(discovery["TunerCount"], 1)
        lineup = json.loads(self.get("/lineup.json"))
        self.assertEqual(lineup[0]["URL"], self.base + "/stream/7.ts")
        self.assertEqual(lineup[0]["GuideNumber"], "12")
        playlist = self.get("/channels.m3u")
        self.assertIn(b'tvg-id="primetime.7"', playlist)
        self.assertNotIn(b"fixture-secret", playlist)
        self.assertEqual(self.fixture.state["media_reads"], 0)
        with self.assertRaises(HTTPError) as error:
            self.get("/stream/99.ts")
        self.assertEqual(error.exception.code, 404)

    def test_tuner_limit_and_redirect_refusal(self):
        self.app.slots.acquire()
        try:
            with self.assertRaises(HTTPError) as error:
                self.get("/stream/7.ts")
            self.assertEqual(error.exception.code, 503)
        finally:
            self.app.slots.release()
        with self.assertRaises(HTTPError):
            adapter.open_url(self.fixture.state["base"] + "/redirect?api_key=fixture-secret")
        self.assertFalse(self.fixture.state.get("stolen", False))

    def test_hls_proxy_and_closed_capabilities(self):
        self.app.registry.begin("hls-test")
        source = self.app.registry.add(self.fixture.state["base"] + "/live/index.m3u8", "hls-test")
        with urlopen(source) as response:
            playlist = response.read().decode()
        self.assertNotIn("secret", playlist)
        segment = playlist.splitlines()[-1]
        with urlopen(segment) as response:
            self.assertEqual(response.read(), b"fixture-media")
        self.app.registry.remove("hls-test")
        with self.assertRaises(HTTPError) as error:
            urlopen(segment)
        self.assertEqual(error.exception.code, 404)

    def test_shutdown_terminates_children(self):
        with self.app.process([sys.executable, "-c", "import time; time.sleep(60)"]) as process:
            self.app.close()
            self.assertIsNotNone(process.poll())
        self.assertEqual(self.app.processes, set())

    def test_live_resolver_failure_does_not_end_channel(self):
        current = airing(time.time() - 1, time.time() + 60, airingKind="live")
        self.app.api.now = lambda _: {"current": current}
        self.app.api.get = lambda _: (_ for _ in ()).throw(HTTPError("http://fixture", 404, "gone", {}, None))
        clip = self.app.clip(7)
        self.assertIsNone(clip.url)
        self.assertEqual(clip.duration, 5)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_failed_media_recovers_to_slate_and_retries(self):
        # Missing file is deliberately rejected by the fixture, then an off-air
        # schedule takes over. Exercise the real encoder, not a stubbed response.
        calls = []
        def clip(_):
            calls.append(True)
            if len(calls) == 1:
                return adapter.Clip(self.fixture.state["base"] + "/missing.mp4", 0, 5)
            return adapter.Clip(None, 0, 1)
        self.app.clip = clip
        client, peer = socket.socketpair()
        stream = self.app.stream(7, client)
        try:
            first = next(stream)
            self.assertEqual(first[0], 0x47)
            deadline = time.monotonic() + 8
            while len(calls) < 2 and time.monotonic() < deadline:
                next(stream)
            self.assertGreaterEqual(len(calls), 2)
        finally:
            stream.close()
            client.close()
            peer.close()
        self.assertEqual(self.app.processes, set())
        self.assertEqual(self.app.registry.entries, {})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_private_socket_seek_into_non_faststart_mp4(self):
        directory = Path(self.temp.name)
        media = directory / "seek.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-filter_threads", "1", "-f", "lavfi", "-i",
                        "color=blue:s=160x90:r=15:d=12", "-vf",
                        "drawbox=c=red:t=fill:enable='lt(t,4)'", "-g", "15", "-threads", "1",
                        "-c:v", "libx264", str(media)], check=True, capture_output=True, timeout=15)
        socket_path = str(directory / "tuner.sock")
        with socketserver.ThreadingUnixStreamServer(socket_path, PrivateSourceFixture) as upstream:
            video = media.read_bytes()
            metadata = video.index(b"moov") - 4
            self.assertGreater(metadata, video.index(b"mdat"))
            # A padding atom after mdat keeps media offsets intact and pushes moov beyond
            # FFmpeg's read buffer, so the test exercises a nonzero HTTP range.
            padding = 512 * 1024
            upstream.video = video[:metadata] + padding.to_bytes(4, "big") + b"free" + bytes(padding - 8) + video[metadata:]
            upstream.ranges = []
            threading.Thread(target=upstream.serve_forever, daemon=True).start()
            self.app.api.tuner_socket = socket_path
            self.app.registry.tuner_socket = socket_path
            upstream.started = time.time() - 5
            try:
                with urlopen(self.base + "/stream/7.ts", timeout=12) as response:
                    packets = response.read(188 * 80)
                self.assertTrue(any(value and value != "bytes=0-" for value in upstream.ranges))
            finally:
                upstream.shutdown()
        decoded = subprocess.run(["ffmpeg", "-v", "error", "-filter_threads", "1", "-threads", "1",
                                  "-i", "pipe:0", "-frames:v", "1", "-vf", "scale=1:1",
                                  "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                                 input=packets, capture_output=True, check=True, timeout=10)
        self.assertEqual(len(decoded.stdout), 3, decoded.stderr)
        red, _, blue = decoded.stdout
        self.assertGreater(blue, 150)
        self.assertLess(red, 50)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_stream_boundaries_and_disconnect(self):
        for color in ("red", "blue"):
            args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=320x180:r=30"]
            if color == "red":
                args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-c:a", "aac"]
            args += ["-t", "6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                     str(Path(self.temp.name) / f"{color}.mp4")]
            subprocess.run(args, check=True, capture_output=True, timeout=15)
        self.fixture.state["start"] = time.time()
        destination = Path(self.temp.name) / "capture.ts"
        # Read over HTTP exactly as Jellyfin's SharedHttpStream would.
        with urlopen(self.base + "/stream/7.ts", timeout=30) as response, destination.open("wb") as output:
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                output.write(response.read(188 * 32))
        # A disconnected viewer must release its tuner and upstream capabilities.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.app.slots.acquire(blocking=False):
                self.app.slots.release()
                break
            time.sleep(.05)
        else:
            self.fail("Tuner was not released after disconnect")
        self.assertEqual(self.app.registry.entries, {})
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_packets", "-of", "json",
                                str(destination)], capture_output=True, check=True, timeout=10)
        self.assertEqual(probe.stderr, b"")
        parsed = json.loads(probe.stdout)
        self.assertEqual({s["codec_name"] for s in parsed["streams"]}, {"h264", "aac"})
        by_stream = {}
        for packet in parsed["packets"]:
            timestamp = float(packet["dts_time"])
            previous = by_stream.get(packet["stream_index"], -1)
            self.assertGreater(timestamp, previous)
            by_stream[packet["stream_index"]] = timestamp
        # The viewer deliberately disconnects at an arbitrary TS packet, possibly
        # halfway through the final video frame. Decode through all transitions,
        # but exclude that intentionally truncated tail from decoder-error checks.
        decode_duration = min(by_stream.values()) - 1
        self.assertGreater(decode_duration, 5)
        decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", str(destination), "-t", str(decode_duration),
                                  "-vf", "fps=1,scale=1:1",
                                  "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                                 capture_output=True, check=True, timeout=10)
        self.assertEqual(decoded.stderr, b"")
        pixels = list(zip(*(iter(decoded.stdout),) * 3))
        self.assertTrue(any(r > 150 and b < 50 for r, g, b in pixels), pixels)
        self.assertTrue(any(b > 150 and r < 50 for r, g, b in pixels), pixels)
        self.assertGreaterEqual(self.fixture.state["reads"], 4)


if __name__ == "__main__":
    unittest.main()
