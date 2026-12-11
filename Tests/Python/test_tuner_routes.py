"""Port of `TunerRoutesTests.swift`, plus `TunerMediaTransport` against a local HTTP fixture (the Swift side covers
the transport in `Scripts/smoke-test.py`). Synthetic data only; nothing leaves the loopback interface."""
from __future__ import annotations

import http.client
import http.server
import socket
import threading
import time
import unittest

from primetime import swiftjson
from primetime.app import AppServices, make_router
from primetime.channels.channel_store import ChannelDraft, ChannelStore
from primetime.configuration import JellyfinConfiguration
from primetime.operations.tuner_routes import TunerSourceResponse, make_tuner_router
from primetime.providers.jellyfin_client import JellyfinClient
from primetime.providers.tuner_media_transport import TunerMediaTransport, TunerTransferError, _TunerSourceLease
from support import RunningServer, test_database


class TunerRouteTests(unittest.TestCase):
    def test_private_tuner_uses_scheduled_source_and_keeps_media_off_the_public_router(self):
        db = test_database()
        db.run("""
            INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
            VALUES (100, 'tuner-item', 'movie', 'Fixture', 'Fixture', 'fixture', 36000000000)
            """)
        channel = ChannelStore(db).create(ChannelDraft(name="Fixture", number=101), now="fixture")
        now = int(time.time())
        db.run("""
            INSERT INTO airings (id, channel_id, start, end, item_id, seq_index, in_point, out_point, loop, airing_kind)
            VALUES (1, ?, ?, ?, 100, 0, 12, 34, 1, 'fallback')
            """, channel, now - 10, now + 30)
        configuration = JellyfinConfiguration("http://internal:8096/jellyfin", "fixture-key")
        provider = JellyfinClient(configuration)
        services = AppServices(db=db, provider=provider)
        route = f"/v1/channels/{channel}/airings/1/source"
        seen: list[str | None] = []

        def open_source(request):
            self.assertEqual(request.full_url, "http://internal:8096/jellyfin/Videos/tuner-item/stream?static=true")
            self.assertEqual(request.get_header("Authorization"), 'MediaBrowser Token="fixture-key"')
            self.assertIsNone(request.get_header("Cookie"))
            media_range = request.get_header("Range")
            seen.append(media_range)
            if media_range == "bytes=100-150":
                return TunerSourceResponse(416, {"Content-Range": "bytes */100"}, b"redact")
            self.assertIn(media_range, ("bytes=12-14", "bytes=0-0"))
            return TunerSourceResponse(206, {"Content-Range": "bytes 12-14/100", "Content-Length": "3",
                                             "Content-Type": "video/x-matroska", "Accept-Ranges": "bytes",
                                             "Set-Cookie": "fixture-key", "Location": "http://private/"}, b"xyz")

        private = RunningServer(self, make_tuner_router(services, clock=lambda: now, open=open_source))
        data = private.request("GET", f"/v1/channels/{channel}/now").json()
        current = data["current"]
        self.assertEqual(current["sourcePath"], route)
        self.assertEqual((current["inPoint"], current["outPoint"]), (12, 34))
        self.assertEqual((current["airingKind"], current["loop"]), ("fallback", True))
        self.assertNotIn("streamURL", current)
        for method in ("GET", "HEAD"):
            response = private.request(method, route, headers={"Range": "bytes=12-14", "Cookie": "ignored"})
            self.assertEqual(response.status, 206)
            self.assertEqual(response.header("Content-Range"), "bytes 12-14/100")
            self.assertEqual(response.header("Content-Length"), "3")
            self.assertEqual(response.header("Cache-Control"), "no-store")
            self.assertIsNone(response.header("Set-Cookie"))
            self.assertIsNone(response.header("Location"))
            self.assertEqual(response.body, b"" if method == "HEAD" else b"xyz")
        unsatisfiable = private.request("GET", route, headers={"Range": "bytes=100-150"})
        self.assertEqual((unsatisfiable.status, unsatisfiable.header("Content-Range")), (416, "bytes */100"))
        self.assertEqual(unsatisfiable.body, b"")
        self.assertEqual(private.request("GET", route, headers={"Range": "bytes=0-1,3-4"}).status, 400)
        self.assertEqual(private.request("GET", "/v1/channels/999/airings/1/source").status, 404)
        self.assertIn(b"available", private.request("GET", "/v1/source-status").body)

        public = RunningServer(self, make_router(services))
        for endpoint in [route, "/api/ondemand", "/api/settings/appletv", "/api/setup", "/api/settings/transition-clips",
                         "/api/settings/live", f"/api/channels/{channel}/live", f"/v1/channels/{channel}/now",
                         "/v1/source-status"]:
            self.assertEqual(public.request("GET", endpoint).status, 404, endpoint)
        for endpoint in ["/api/setup/jellyfin/viewer", "/api/setup/tv-connected", "/api/items/100/played",
                         "/api/playback/problems"]:
            self.assertEqual(public.request("POST", endpoint).status, 404, endpoint)
        for endpoint in [f"/api/now?id={channel}", "/api/guide", "/api/guide.xml"]:
            response = public.request("GET", endpoint)
            self.assertEqual(response.status, 200, endpoint)
            for secret in (b"streamURL", b"fixture-key", b"sourcePath"):
                self.assertNotIn(secret, response.body)

    def test_source_errors_never_pass_upstream_details_on(self):
        db = test_database()
        db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) "
               "VALUES (1, 'tuner-item', 'movie', 'Fixture', 'Fixture', 'fixture')")
        channel = ChannelStore(db).create(ChannelDraft(name="Fixture"), now="fixture")
        db.run("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) VALUES (1, ?, 0, 4102444800, 1, 0)",
               channel)
        route = f"/v1/channels/{channel}/airings/1/source"
        cases = [(TunerSourceResponse(404), 404), (TunerSourceResponse(500, {"X-Detail": "fixture-key"}, b"path"), 502),
                 (TunerSourceResponse(200, {"Content-Length": "1"}, b"x"), 502)]  # a 200 answer to a range request
        for upstream, status in cases:
            services = AppServices(db=db, provider=JellyfinClient(JellyfinConfiguration("http://nas", "fixture-key")))
            cancelled = []
            upstream.cancel = lambda: cancelled.append(True)
            server = RunningServer(self, make_tuner_router(services, open=lambda _, u=upstream: u))
            response = server.request("GET", route, headers={"Range": "bytes=0-"})
            self.assertEqual(response.status, status)
            self.assertNotIn(b"fixture-key", response.body)
            self.assertEqual(cancelled, [True])

        def failing(_):
            raise OSError("http://nas/Videos?api_key=fixture-key refused")
        services = AppServices(db=db, provider=JellyfinClient(JellyfinConfiguration("http://nas", "fixture-key")))
        server = RunningServer(self, make_tuner_router(services, open=failing))
        response = server.request("GET", route)
        self.assertEqual((response.status, response.body), (502, b""))
        self.assertEqual(server.request("GET", "/v1/source-status").json(), {"sourceAccess": "unavailable"})
        self.assertEqual(server.request("GET", route, headers={"Range": "bytes=" + "1" * 60 + "-"}).status, 400)
        # Without a Jellyfin provider there is no source.
        unconfigured = RunningServer(self, make_tuner_router(AppServices(db=db)))
        self.assertEqual(unconfigured.request("GET", route).status, 503)
        self.assertEqual(unconfigured.request("GET", "/v1/source-status").json(), {"sourceAccess": "unavailable"})
        db.run("UPDATE items SET missing = 1")
        self.assertEqual(unconfigured.request("GET", "/v1/source-status").json(), {"sourceAccess": "missing"})
        self.assertEqual(unconfigured.request("GET", route).status, 404)
        db.run("DELETE FROM airings")
        self.assertEqual(unconfigured.request("GET", "/v1/source-status").json(), {"sourceAccess": "unchecked"})


# MARK: TunerMediaTransport


class _Fixture(http.server.BaseHTTPRequestHandler):
    """A Jellyfin static stream: answers only single closed ranges, like the smoke test's fixture."""

    protocol_version = "HTTP/1.1"
    source = bytes(range(256)) * 8193  # just over one 2 MiB block
    ranges: list[tuple[int, int]] = []
    headers_seen: list[dict[str, str]] = []
    mode = "normal"

    def do_GET(self):
        cls = type(self)
        cls.headers_seen.append(dict(self.headers.items()))
        if self.path != "/Videos/item/stream?static=true":
            self._send(404, {})
            return
        if cls.mode == "redirect":
            self._send(302, {"Location": "http://127.0.0.1:1/redirect-target"})
            return
        if cls.mode == "ignore-range":
            self._send(200, {"Content-Type": "video/mp4"}, cls.source[:10])
            return
        first, last = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
        cls.ranges.append((first, last))
        tag = '"v1"' if cls.mode != "changing" or len(cls.ranges) == 1 else '"v2"'
        self._send(206, {"Content-Type": "video/x-matroska", "ETag": tag,
                         "Content-Range": f"bytes {first}-{last}/{len(cls.source)}"}, cls.source[first:last + 1])

    def _send(self, status, headers, body=b""):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class TunerMediaTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Fixture)
        cls.thread = threading.Thread(target=cls.fixture.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.shutdown()
        cls.fixture.server_close()
        cls.thread.join()

    def setUp(self):
        _Fixture.ranges, _Fixture.headers_seen, _Fixture.mode = [], [], "normal"
        configuration = JellyfinConfiguration(f"http://127.0.0.1:{self.fixture.server_port}", "fixture-key")
        self.client = JellyfinClient(configuration)

    def open(self, media_range=None, method="GET", item="item"):
        return TunerMediaTransport.open(self.client.tuner_source_request(item, method, media_range))

    def test_ranges_are_read_in_bounded_blocks(self):
        source = _Fixture.source
        response = self.open("bytes=17-")
        self.assertEqual(response.status, 206)
        self.assertEqual(response.headers.get("Content-Range"), f"bytes 17-{len(source) - 1}/{len(source)}")
        self.assertEqual(response.headers.get("Content-Length"), str(len(source) - 17))
        self.assertEqual((response.headers.get("Content-Type"), response.headers.get("Accept-Ranges")),
                         ("video/x-matroska", "bytes"))
        self.assertEqual(_Fixture.ranges, [(0, 0)])  # only the probe until the body is read
        self.assertEqual(b"".join(response.body), source[17:])
        self.assertEqual(_Fixture.ranges, [(0, 0), (17, 17 + 2 * 1024 * 1024 - 1), (17 + 2 * 1024 * 1024, len(source) - 1)])
        self.assertTrue(all(seen.get("If-Range") == '"v1"' for seen in _Fixture.headers_seen[1:]))
        self.assertTrue(all(seen.get("Authorization") == 'MediaBrowser Token="fixture-key"'
                            for seen in _Fixture.headers_seen))
        whole = self.open()
        self.assertEqual((whole.status, whole.headers.get("Content-Range")), (200, None))
        whole.cancel()
        head = self.open("bytes=-16", method="HEAD")
        self.assertEqual((head.status, head.headers.get("Content-Length"), head.body), (206, "16", b""))
        self.assertEqual(b"".join(self.open("bytes=-16").body), source[-16:])
        self.assertEqual(b"".join(self.open("bytes=0-0").body), source[:1])
        self.assertEqual(b"".join(self.open("bytes=5-9").body), source[5:10])
        past = self.open(f"bytes={len(source)}-")
        self.assertEqual((past.status, past.headers.get("Content-Range")), (416, f"bytes */{len(source)}"))
        missing = self.open(item="other")
        self.assertEqual(missing.status, 404)

    def test_redirects_short_answers_and_changed_files_are_unavailable(self):
        for mode in ("redirect", "ignore-range"):
            _Fixture.mode = mode
            with self.assertRaises(TunerTransferError):
                self.open("bytes=0-")
        self.assertFalse(any(seen.get("Host", "").endswith(":1") for seen in _Fixture.headers_seen))
        _Fixture.mode = "changing"
        response = self.open("bytes=1-")
        with self.assertRaises(TunerTransferError):
            b"".join(response.body)

    def test_at_most_sixteen_sources_are_open(self):
        open_bodies = [self.open("bytes=0-") for _ in range(16)]
        with self.assertRaises(TunerTransferError):
            self.open("bytes=0-")
        for response in open_bodies:
            response.cancel()
        self.assertEqual(self.open("bytes=0-0").status, 206)
        # A finished body and a HEAD release their slot too.
        for _ in range(20):
            b"".join(self.open("bytes=0-3").body)
            self.open("bytes=0-3", method="HEAD")
        held = [_TunerSourceLease.acquire() for _ in range(16)]
        self.assertTrue(all(lease is not None for lease in held))
        for lease in held:
            lease.release()

    def test_tuner_router_streams_through_a_unix_socket(self):
        import os
        import tempfile
        from primetime.web import UnixServer
        db = test_database()
        db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) "
               "VALUES (1, 'item', 'movie', 'Fixture', 'Fixture', 'fixture')")
        channel = ChannelStore(db).create(ChannelDraft(name="Fixture"), now="fixture")
        db.run("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) VALUES (1, ?, 0, 4102444800, 1, 0)",
               channel)
        folder = tempfile.mkdtemp(prefix="pt-", dir="/tmp")
        self.addCleanup(os.rmdir, folder)
        path = os.path.join(folder, "s.sock")
        server = UnixServer(make_tuner_router(AppServices(db=db, provider=self.client)), path).start()
        self.addCleanup(server.shutdown)

        class Connection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(path)

        connection = Connection("localhost", timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", f"/v1/channels/{channel}/airings/1/source", headers={"Range": "bytes=17-"})
        response = connection.getresponse()
        self.assertEqual(response.status, 206)
        self.assertEqual(response.read(), _Fixture.source[17:])
        connection.request("GET", "/v1/source-status")
        self.assertEqual(swiftjson.loads(connection.getresponse().read()), {"sourceAccess": "available"})


if __name__ == "__main__":
    unittest.main()
