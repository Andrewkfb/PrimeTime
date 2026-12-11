"""The HTTP layer. Expected headers and bodies were measured against the Swift server (Hummingbird 2.28)."""
from __future__ import annotations

import contextlib
import errno
import http.client
import io
import os
import socket
import stat
import tempfile
import time
import unittest
from dataclasses import dataclass
from http import HTTPStatus

from primetime import web
from primetime.web import FileMiddleware, HTTPError, Request, Response, Router, Server, UnixServer, percent_decode
from support import RunningServer, scratch


@dataclass
class Item:
    id: int
    name: str
    note: str | None = None


@dataclass
class Create:
    name: str
    count: int | None = None


def routes(root: bool = True) -> Router:
    router = Router()
    router.get("health", lambda request: {"status": "ok"})
    if root:
        router.get("/", lambda request: "root")
    api = router.group("api")
    api.get("items/:id", lambda request: Item(id=request.params.require_int("id"), name=request.params["id"]))
    api.get("items/new", lambda request: "literal")
    api.post("items", lambda request: request.decode(Create))
    api.put("items/:id", lambda request: None)
    api.delete("items/:id", lambda request: HTTPStatus.ACCEPTED)
    api.get("text", lambda request: "héllo")
    api.get("bytes", lambda request: b"\x00\x01")
    api.get("query", lambda request: {"limit": request.query.get_int("limit"), "q": request.query.get("q"),
                                      "flag": request.query.get("flag"), "all": request.query.get_all("q")})
    api.get("custom", lambda request: Response(201, [("X-One", "1"), ("Content-Type", "text/csv")], b"a,b"))
    api.get("missing", lambda _: (_ for _ in ()).throw(HTTPError(HTTPStatus.NOT_FOUND, "No such thing.")))
    api.get("bare-error", lambda _: (_ for _ in ()).throw(HTTPError(HTTPStatus.CONFLICT, headers=[("X-Why", "y")])))
    api.get("crash", lambda _: (_ for _ in ()).throw(ValueError("secret-token-in-message")))
    api.post("echo", lambda request: request.body)
    api.post("json", lambda request: {"parsed": request.json()})
    api.post("small", lambda request: request.read_body(4))
    api.get("stream", lambda request: Response(200, [("Content-Type", "text/plain")], iter([b"one", b"", b"two"])))
    api.get("sized-stream", lambda request: Response(200, [("Content-Length", "6")], iter([b"abc", b"def"])))
    nested = api.group("v2/").group("/deep")
    nested.patch("thing", lambda request: {"method": request.method})
    router.get("a/:x/c", lambda request: {"x": request.params["x"]})
    router.get("a/b/d", lambda request: "d")
    router.get("channels/:id", lambda request: "id")
    router.get("channels/new/x", lambda request: "x")
    return router


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.server = RunningServer(self, routes())

    def test_literals_win_parameters_are_raw_and_slashes_are_ignored(self):
        self.assertEqual(self.server.request("GET", "/api/items/new").text, "literal")
        self.assertEqual(self.server.request("GET", "/api/items/12").json(), {"id": 12, "name": "12"})
        self.assertEqual(self.server.request("GET", "//api//items/12/").json(), {"id": 12, "name": "12"})
        self.assertEqual(self.server.request("GET", "/health?x=1").json(), {"status": "ok"})
        self.assertEqual(self.server.request("GET", "/").text, "root")
        self.assertEqual(self.server.request("PATCH", "/api/v2/deep/thing").json(), {"method": "PATCH"})
        bad = self.server.request("GET", "/api/items/abc")
        self.assertEqual(bad.status, 400)
        self.assertEqual(bad.json(), {"error": {"message": "Parameter 'abc' can not be converted to the expected type (Int)"}})
        self.assertEqual(self.server.request("GET", "/api/items/a%20b").status, 400)

    def test_trie_backtracks_but_not_on_the_last_segment(self):
        self.assertEqual(self.server.request("GET", "/a/b/c").json(), {"x": "b"})
        self.assertEqual(self.server.request("GET", "/a/b/d").text, "d")
        # Hummingbird matches the handler-less literal `new` and does not fall back to `:id`.
        self.assertEqual(self.server.request("GET", "/channels/new").status, 404)
        self.assertEqual(self.server.request("GET", "/channels/7").text, "id")

    def test_unknown_routes_and_methods_are_bare_404s(self):
        for method, path in [("GET", "/nope"), ("POST", "/health"), ("HEAD", "/health"), ("GET", "/api")]:
            response = self.server.request(method, path)
            self.assertEqual(response.status, 404, path)
            self.assertEqual(response.body, b"")
            self.assertEqual(response.header("Content-Length"), "0")
            self.assertIsNotNone(response.header("Date"))
            self.assertIsNone(response.header("Server"))

    def test_return_values_become_responses_like_hummingbird(self):
        health = self.server.request("GET", "/health")
        self.assertEqual(health.header_names(), ["Content-Type", "Content-Length", "Date"])
        self.assertEqual(health.header("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(health.body, b'{"status":"ok"}')
        created = self.server.request("POST", "/api/items", '{"name":"a/b"}')
        self.assertEqual((created.status, created.body), (200, b'{"name":"a\\/b"}'))
        empty = self.server.request("PUT", "/api/items/1", "")
        self.assertEqual((empty.status, empty.body, empty.header("Content-Length")), (204, b"", None))
        accepted = self.server.request("DELETE", "/api/items/1")
        self.assertEqual((accepted.status, accepted.header("Content-Length")), (202, "0"))
        text = self.server.request("GET", "/api/text")
        self.assertEqual((text.header("Content-Type"), text.text), ("text/plain; charset=utf-8", "héllo"))
        data = self.server.request("GET", "/api/bytes")
        self.assertEqual((data.header("Content-Type"), data.body), ("application/octet-stream", b"\x00\x01"))
        custom = self.server.request("GET", "/api/custom")
        self.assertEqual(custom.status, 201)
        self.assertEqual(custom.header_names(), ["X-One", "Content-Type", "Content-Length", "Date"])

    def test_errors(self):
        missing = self.server.request("GET", "/api/missing")
        self.assertEqual((missing.status, missing.body), (404, b'{"error":{"message":"No such thing."}}'))
        bare = self.server.request("GET", "/api/bare-error")
        self.assertEqual((bare.status, bare.body, bare.header("X-Why"), bare.header("Content-Length")),
                         (409, b"", "y", "0"))
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            crash = self.server.request("GET", "/api/crash")
        self.assertEqual((crash.status, crash.body, crash.header("Content-Length")), (500, b"", "0"))
        self.assertIn("ValueError", log.getvalue())
        self.assertNotIn("secret", log.getvalue())

    def test_request_bodies_decode_with_hummingbird_messages(self):
        cases = {
            "{bad": "The given data was not valid input: The given data was not valid JSON.",
            "": "The given data was not valid input: The given data was not valid JSON.",
            "{}": "Coding key `name` not found.",
            '{"name":5}': "Type mismatch for `name` key, expected `String` type.",
        }
        for body, message in cases.items():
            response = self.server.request("POST", "/api/items", body)
            self.assertEqual(response.status, 400, body)
            self.assertEqual(response.json(), {"error": {"message": message}})
        self.assertEqual(self.server.request("POST", "/api/json", "[1,2]").json(), {"parsed": [1, 2]})
        self.assertEqual(self.server.request("POST", "/api/json", "nope").status, 400)

    def test_body_limits(self):
        self.assertEqual(self.server.request("POST", "/api/echo", b"x" * 1000).body, b"x" * 1000)
        too_large = self.server.request("POST", "/api/echo", b"x" * (2 * 1024 * 1024 + 1))
        self.assertEqual((too_large.status, too_large.body), (413, b""))
        self.assertEqual(self.server.request("POST", "/api/small", b"1234").body, b"1234")
        self.assertEqual(self.server.request("POST", "/api/small", b"12345").status, 413)

    def test_chunked_request_body(self):
        raw = self.server.raw(b"POST /api/echo HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n"
                              b"Connection: close\r\n\r\n3\r\nabc\r\n2;ext=1\r\nde\r\n0\r\n\r\n")
        self.assertTrue(raw.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertTrue(raw.endswith(b"\r\n\r\nabcde"))

    def test_query_parameters(self):
        query = self.server.request("GET", "/api/query?limit=+5&q=a%20b+c&flag&q=second&bad=%zz").json()
        self.assertEqual(query, {"limit": 5, "q": "a b+c", "flag": "", "all": ["a b+c", "second"]})
        self.assertEqual(self.server.request("GET", "/api/query?limit=%205").json()["limit"], None)
        self.assertEqual(self.server.request("GET", "/api/query?limit=99999999999999999999").json()["limit"], None)

    def test_streams_and_keep_alive(self):
        connection = self.server.connection()
        connection.request("GET", "/api/stream")
        first = connection.getresponse()
        self.assertEqual(first.getheader("Transfer-Encoding"), "chunked")
        self.assertEqual(first.read(), b"onetwo")
        connection.request("GET", "/api/sized-stream")
        second = connection.getresponse()
        self.assertEqual((second.getheader("Content-Length"), second.read()), ("6", b"abcdef"))
        connection.request("GET", "/health")
        self.assertEqual(connection.getresponse().read(), b'{"status":"ok"}')
        connection.close()

    def test_unread_bodies_are_skipped_or_close_the_connection(self):
        connection = self.server.connection()
        connection.request("POST", "/api/small", body=b"x" * (3 * 1024 * 1024))
        self.assertEqual(connection.getresponse().read(), b"")
        connection.request("POST", "/api/small", body=b"ok")
        self.assertEqual(connection.getresponse().read(), b"ok")  # the same connection was kept
        connection.close()
        raw = self.server.raw(b"POST /api/small HTTP/1.1\r\nHost: x\r\nContent-Length: 104857600\r\n\r\n")
        self.assertTrue(raw.startswith(b"HTTP/1.1 413 Content Too Large\r\nContent-Length: 0\r\nConnection: close\r\n"))

    def test_percent_decoding(self):
        self.assertEqual(percent_decode("a%20b%C3%A9+"), "a bé+")
        self.assertIsNone(percent_decode("%zz"))
        self.assertIsNone(percent_decode("%"))
        self.assertIsNone(percent_decode("%ff"))
        self.assertEqual(Request("GET", "/x?a=1#frag", {"X-A": "b"}).query.get("a"), "1")
        self.assertEqual(Request("GET", "http://host:1/p/q?z=2").path, "/p/q")


class StaticFileTests(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.index = os.path.join(self.root, "index.html")
        with open(self.index, "wb") as handle:
            handle.write(bytes(range(256)) * 6 + b"x" * 238)  # 1774 bytes, like the admin's index.html
        os.utime(self.index, (1796401611, 1796401611))  # Fri, 04 Dec 2026 16:26:51 GMT
        os.makedirs(os.path.join(self.root, "src"))
        for name, data in {"styles.css": b"body{}", "app.js": b"1", "logo.PNG": b"\x89PNG", "notes": b"n",
                           "src/module.js": b"export {}", "empty.txt": b""}.items():
            with open(os.path.join(self.root, name), "wb") as handle:
                handle.write(data)
        router = routes(root=False)
        router.get("api/thing/:id", lambda _: (_ for _ in ()).throw(HTTPError(404, "No thing.")))
        router.add_middleware(FileMiddleware(self.root, cache_control=[("text/*", "no-cache")],
                                             search_for_index_html=True))
        self.server = RunningServer(self, router)

    def test_index_headers_match_the_swift_server(self):
        response = self.server.request("GET", "/")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header_names(), ["Content-Length", "Last-Modified", "ETag", "Accept-Ranges",
                                                   "Content-Type", "Cache-Control", "Date"])
        self.assertEqual(response.header("Content-Length"), "1774")
        self.assertEqual(response.header("Last-Modified"), "Fri, 04 Dec 2026 16:26:51 GMT")
        # The Swift server sent exactly this ETag for a 1774-byte index.html with this modification time.
        self.assertEqual(response.header("ETag"), 'W/"053739363430313631312e302d313737"')
        self.assertEqual((response.header("Content-Type"), response.header("Cache-Control")), ("text/html", "no-cache"))
        self.assertEqual(len(response.body), 1774)
        self.assertEqual(self.server.request("GET", "/index%2Ehtml").body, response.body)
        self.assertEqual(self.server.request("GET", "/health").json(), {"status": "ok"})  # routes still win

    def test_types_and_cache_control(self):
        for path, content_type, cache in [("/styles.css", "text/css", "no-cache"),
                                          ("/app.js", "text/javascript", "no-cache"),
                                          ("/logo.PNG", "image/png", None), ("/notes", None, None),
                                          ("/src/module.js", "text/javascript", "no-cache"),
                                          ("/empty.txt", "text/plain", "no-cache")]:
            response = self.server.request("GET", path)
            self.assertEqual(response.status, 200, path)
            self.assertEqual((response.header("Content-Type"), response.header("Cache-Control")),
                             (content_type, cache), path)
        self.assertEqual(self.server.request("GET", "/empty.txt").header("Content-Length"), "0")

    def test_conditional_requests_and_head(self):
        etag = 'W/"053739363430313631312e302d313737"'
        not_modified = self.server.request("GET", "/index.html", headers={"If-None-Match": etag})
        self.assertEqual((not_modified.status, not_modified.body, not_modified.header("Content-Length")),
                         (304, b"", None))
        self.assertEqual(not_modified.header("ETag"), etag)
        listed = self.server.request("GET", "/index.html", headers={"If-None-Match": f'"x", {etag}'})
        self.assertEqual(listed.status, 200)  # Hummingbird compares whole header values
        since = self.server.request("GET", "/index.html", headers={"If-Modified-Since": "Fri, 04 Dec 2026 16:26:51 GMT"})
        self.assertEqual(since.status, 304)
        older = self.server.request("GET", "/index.html", headers={"If-Modified-Since": "Fri, 04 Dec 2026 16:26:50 GMT"})
        self.assertEqual(older.status, 200)
        head = self.server.request("HEAD", "/")
        self.assertEqual((head.status, head.header("Content-Length"), head.body), (200, "1774", b""))

    def test_ranges(self):
        data = self.server.request("GET", "/").body
        first = self.server.request("GET", "/index.html", headers={"Range": "bytes=0-9"})
        self.assertEqual((first.status, first.header("Content-Range"), first.body), (206, "bytes 0-9/1774", data[:10]))
        self.assertEqual(first.header_names()[-2:], ["Content-Range", "Date"])
        suffix = self.server.request("GET", "/index.html", headers={"Range": "bytes=-5"})
        self.assertEqual((suffix.header("Content-Range"), suffix.body), ("bytes 0-5/1774", data[:6]))  # SWIFT-PARITY
        tail = self.server.request("GET", "/index.html", headers={"Range": "bytes=1770-"})
        self.assertEqual((tail.header("Content-Range"), tail.body), ("bytes 1770-1773/1774", data[1770:]))
        multi = self.server.request("GET", "/index.html", headers={"Range": "bytes=0-1,3-4"})
        self.assertEqual(multi.body, data[:2])
        for header in ("bytes=9-2", "foo", "bytes=-", "bytes=99999999999999999999-"):
            invalid = self.server.request("GET", "/index.html", headers={"Range": header})
            self.assertEqual(invalid.status, 416, header)
            self.assertEqual(invalid.json(), {"error": {"message": "Unable to read range requested from file"}})
        ignored = self.server.request("GET", "/index.html", headers={"Range": "bytes=0-9", "If-Range": "xyz"})
        self.assertEqual((ignored.status, len(ignored.body)), (200, 1774))
        honoured = self.server.request("GET", "/index.html", headers={"Range": "bytes=0-9",
                                                                     "If-Range": "Fri, 04 Dec 2026 16:26:51 GMT"})
        self.assertEqual(honoured.status, 206)

    def test_a_range_past_the_end_matches_the_swift_server(self):
        raw = self.server.raw(b"GET /index.html HTTP/1.1\r\nHost: x\r\nRange: bytes=5000-6000\r\n\r\n")
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertIn(b"HTTP/1.1 206 Partial Content\r\nContent-Length: -3226\r\n", head)
        self.assertIn(b"Content-Range: bytes 5000-1773/1774", head)
        self.assertEqual(body, b"x")  # the last byte, then the connection closes

    def test_paths(self):
        traversal = self.server.raw(b"GET /../secret HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertTrue(traversal.startswith(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n"))
        self.assertEqual(self.server.request("GET", "/a..b").status, 400)
        self.assertEqual(self.server.request("GET", "/%2e%2e/x").status, 400)
        invalid = self.server.request("GET", "/%ZZ")
        self.assertEqual((invalid.status, invalid.json()), (400, {"error": {"message": "Invalid percent encoding in URL"}}))
        redirect = self.server.request("GET", "/src")
        self.assertEqual((redirect.status, redirect.header("Location"), redirect.header("Content-Length")),
                         (301, "/src/", "0"))
        self.assertEqual(self.server.request("GET", "/src/").status, 404)
        self.assertEqual(self.server.request("POST", "/index.html").status, 404)
        self.assertEqual(self.server.request("OPTIONS", "/index.html").status, 404)

    def test_a_route_404_keeps_its_message_unless_a_file_exists(self):
        self.assertEqual(self.server.request("GET", "/api/thing/1").json(), {"error": {"message": "No thing."}})
        os.makedirs(os.path.join(self.root, "api", "thing"))
        with open(os.path.join(self.root, "api", "thing", "1"), "wb") as handle:
            handle.write(b"file")
        self.assertEqual(self.server.request("GET", "/api/thing/1").body, b"file")
        self.assertEqual(self.server.request("GET", "/api/missing").json(), {"error": {"message": "No such thing."}})

    def test_etag_format(self):
        self.assertEqual(FileMiddleware.etag(1796401611, 1774), 'W/"053739363430313631312e302d313737"')


class ServerLifecycleTests(unittest.TestCase):
    def test_restarting_on_the_same_port_closes_idle_connections(self):
        router = routes()
        server = Server(router, "127.0.0.1", 0).start()
        port = server.port
        idle = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        idle.request("GET", "/health")
        self.assertEqual(idle.getresponse().read(), b'{"status":"ok"}')
        started = time.monotonic()
        server.shutdown()
        self.assertLess(time.monotonic() - started, 2)
        with self.assertRaises((ConnectionError, http.client.HTTPException, OSError)):
            idle.request("GET", "/health")
            idle.getresponse().read()
        idle.close()
        again = Server(router, "127.0.0.1", port).start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("GET", "/health")
            self.assertEqual(connection.getresponse().status, 200)
            connection.close()
        finally:
            again.shutdown()

    def test_shutdown_without_serving(self):
        Server(routes(), "127.0.0.1", 0).shutdown()

    def test_unix_socket_is_group_writable_and_replaces_a_stale_socket(self):
        directory = tempfile.mkdtemp(prefix="pt-", dir="/tmp")
        self.addCleanup(os.rmdir, directory)
        path = os.path.join(directory, "s.sock")
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(path)
        stale.close()
        server = UnixServer(routes(), path).start()
        try:
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o660)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
                client.sendall(b"GET /health HTTP/1.1\r\nHost: tuner\r\nConnection: close\r\n\r\n")
                response = b""
                while chunk := client.recv(65536):
                    response += chunk
            self.assertTrue(response.startswith(b"HTTP/1.1 200 OK\r\n"))
            self.assertTrue(response.endswith(b'{"status":"ok"}'))
        finally:
            server.shutdown()
        self.assertFalse(os.path.exists(path))
        with open(path, "w") as handle:
            handle.write("not a socket")
        self.addCleanup(os.remove, path)
        with self.assertRaises(OSError):
            UnixServer(routes(), path)


class LargeResponseTests(unittest.TestCase):
    """Found by Scripts/compare-servers.py: a 60 MB backup sent with one `sendall` failed with ENOBUFS on macOS and
    reached the client cut short, while the Swift server delivered it whole."""

    def test_bodies_go_out_in_slices_and_enobufs_is_retried_without_duplicating_bytes(self):
        received = bytearray()
        sizes = []
        failures = iter([True, False, False, True, True])

        def send(piece):
            if next(failures, False):
                raise OSError(errno.ENOBUFS, "No buffer space available")
            taken = min(len(piece), 100_000)  # The kernel may take part of a slice.
            sizes.append(len(piece))
            received.extend(piece[:taken])
            return taken

        body = bytes(range(256)) * 4096  # 1 MiB
        web._send_all(send, body)
        self.assertEqual(bytes(received), body)
        self.assertLessEqual(max(sizes), web._SEND_SLICE)

    def test_other_send_errors_still_end_the_response(self):
        def send(piece):
            raise OSError(errno.EPIPE, "Broken pipe")

        with self.assertRaises(OSError):
            web._send_all(send, b"x" * 10)

    def test_a_large_body_arrives_whole(self):
        body = os.urandom(24 * 1024 * 1024)
        router = Router()
        router.get("big", lambda request: Response(200, [("Content-Type", "application/json")], body))
        server = RunningServer(self, router)
        connection = server.connection()
        connection.request("GET", "/big")
        response = connection.getresponse()
        self.assertEqual(response.getheader("Content-Length"), str(len(body)))
        self.assertEqual(response.read(), body)
        connection.close()


if __name__ == "__main__":
    unittest.main()
