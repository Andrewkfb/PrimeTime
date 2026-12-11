"""Port of the Jellyfin client cases in `ServerTests.swift`, `SetupTests.swift` (sync diagnostics) and `M9Tests.swift`
(collection mirrors), plus the transport and URL details of `JellyfinClient.swift`."""
from __future__ import annotations

import http.server
import json
import threading
import unittest

from primetime import swiftjson
from primetime.configuration import ConfigurationError, JellyfinConfiguration
from primetime.library.batch_edit import MetadataEdit, MetadataField
from primetime.providers.credential_store import PersonalAccount
from primetime.providers.jellyfin_client import JellyfinClient, JellyfinError, URLError, network_transport
from primetime.providers.library_provider import ProviderLibrary
from support_library import query_items, requires, result, url_path


class JellyfinClientTests(unittest.TestCase):
    def test_jellyfin_uses_auth_header_and_preserves_base_path(self):
        config = JellyfinConfiguration("http://nas:8096/jellyfin/", "test-secret")

        def transport(request):
            self.assertEqual(request.full_url, "http://nas:8096/jellyfin/Library/VirtualFolders")
            self.assertEqual(request.get_header("Authorization"), 'MediaBrowser Token="test-secret"')
            self.assertIsNone(request.get_header("X-emby-token"))
            return result(200, '[{"ItemId":"movies","Name":"Movies","CollectionType":"movies","Locations":["/media/Movies"]},'
                               '{"ItemId":"videos","Name":"Home Videos","CollectionType":null}]')

        client = JellyfinClient(config, transport)
        self.assertEqual(client.libraries(), [
            ProviderLibrary(id="movies", name="Movies", kind="movies", locations=["/media/Movies"]),
            ProviderLibrary(id="videos", name="Home Videos", kind=None, locations=[])])
        self.assertEqual(client.web_url("abc"), "http://nas:8096/jellyfin/web/#/details?id=abc")
        self.assertEqual(JellyfinClient(JellyfinConfiguration("http://nas:8096", "k"), transport).web_url("x y"),
                         "http://nas:8096")

    def test_jellyfin_rejects_authentication_failure_and_malformed_data(self):
        config = JellyfinConfiguration("https://nas", "test-secret")
        with self.assertRaises(JellyfinError):
            JellyfinClient(config, lambda _: result(401)).libraries()
        with self.assertRaises(swiftjson.DecodeError):
            JellyfinClient(config, lambda _: result(200, "not JSON")).libraries()

    def test_sync_400_names_the_endpoint_and_rejected_parameter_but_not_its_value(self):
        body = '{"title":"One or more validation errors occurred.","errors":{"userId":["The value \'secret-name\' is not valid."]}}'
        client = JellyfinClient(JellyfinConfiguration("http://nas:8096", "admin-key",
                                                      personal_account=PersonalAccount(user_id="bob")),
                                lambda _: result(400, body))
        with self.assertRaises(JellyfinError) as caught:
            client.items(["x"])
        text = caught.exception.description
        self.assertIn("HTTP 400 for Items", text)
        self.assertIn("userId", text)
        self.assertIn("not their username", text)
        self.assertNotIn("secret-name", text)
        self.assertNotIn("admin-key", text)

    def test_non_validation_failures_stay_generic(self):
        client = JellyfinClient(JellyfinConfiguration("http://nas:8096", "k", personal_account=PersonalAccount(user_id="bob")),
                                lambda _: result(500, '{"errors":{"userId":["x"]}}'))
        with self.assertRaises(JellyfinError) as caught:
            client.libraries()
        self.assertEqual(str(caught.exception), "Jellyfin returned HTTP 500 for Library/VirtualFolders.")

    def test_item_queries_carry_the_personal_account_and_escape_plus(self):
        seen = []

        def transport(request):
            seen.append(request)
            return result(200, '{"Items":[{"Id":"a","Name":"A","Type":"Movie","UserData":{"Played":true}}],'
                               '"TotalRecordCount":1}')

        without = JellyfinClient(JellyfinConfiguration("http://nas", "k"), transport)
        self.assertFalse(without.items(["a+b"])[0].user_data.played)
        url = seen[-1].full_url
        self.assertIn("ids=a%2Bb", url)
        self.assertIn("enableUserData=false", url)
        self.assertNotIn("userId=", url)
        names = [name for name, _ in query_items(seen[-1])]
        self.assertEqual(names, sorted(names))
        with_account = JellyfinClient(JellyfinConfiguration("http://nas", "k", personal_account=PersonalAccount(
            user_id="u1")), transport)
        self.assertTrue(with_account.items(["a"])[0].user_data.played)
        self.assertIn(("userId", "u1"), query_items(seen[-1]))
        self.assertIn(("limit", "50"), query_items(seen[-1]))
        self.assertEqual(with_account.user_data(["a"])[0].user_data.played, True)
        self.assertEqual(without.user_data(["a"]), [])

    def test_range_reads_images_and_tuner_requests(self):
        def transport(request):
            path = url_path(request)
            if path.endswith("stream.mp4"):
                self.assertEqual(request.get_header("Range"), "bytes=0-15")
                return result(206, b"x" * 16, {"content-range": "bytes 0-15/123456"})
            if path == "/jf/Items/abc/Images/Primary":
                self.assertEqual(dict(query_items(request)), {"maxHeight": "360", "quality": "90", "tag": "t"})
                return result(200, b"img", {"Content-Type": "image/png"})
            return result(404)

        client = JellyfinClient(JellyfinConfiguration("http://nas/jf", "k"), transport)
        read = client.read_bytes("abc", (0, 15))
        self.assertEqual((len(read.data), read.total_size), (16, 123456))
        self.assertEqual(client.image("abc", "t", 360), (b"img", "image/png"))
        self.assertIsNone(client.image("missing", None, 360))
        with self.assertRaises(JellyfinError):
            JellyfinClient(JellyfinConfiguration("http://nas", "k"), lambda _: result(200)).read_bytes("a", (0, 15))
        empty = JellyfinClient(JellyfinConfiguration("http://nas", "k"),
                               lambda _: result(416, b"ignored", {"Content-Range": "bytes */99"})).read_bytes("a", (0, 15))
        self.assertEqual((empty.data, empty.total_size), (b"", 99))
        source = client.tuner_source_request("abc", "HEAD", "bytes=0-0")
        self.assertEqual(source.full_url, "http://nas/jf/Videos/abc/stream?static=true")
        self.assertEqual((source.get_method(), source.get_header("Range"), source.get_header("Accept-encoding")),
                         ("HEAD", "bytes=0-0", "identity"))

    def test_edits_keep_unknown_fields(self):
        posted = []

        def transport(request):
            if request.get_method() == "POST":
                posted.append(json.loads(request.data))
                return result(204)
            return result(200, '{"Id":"i","Genres":["A"],"Studios":[{"Name":"Pixar","Id":"x"}],"Other":1,"Path":"/p"}')

        client = JellyfinClient(JellyfinConfiguration("http://nas", "k"), transport)
        recorded = []
        client.edit_item_recorded("i", [MetadataEdit(field=MetadataField.genres, op="add", values=["B"])], None,
                                  lambda before, after: recorded.append((before, after)))
        self.assertEqual(recorded, [({"genres": ["A"]}, {"genres": ["A", "B"]})])
        self.assertEqual(posted[0]["Genres"], ["A", "B"])
        self.assertEqual((posted[0]["Other"], posted[0]["Path"]), (1, "/p"))

    def test_network_transport_returns_statuses_and_never_follows_redirects(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b'{"errors":{"userId":["x"]}}'
                self.send_response(400)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        import urllib.request
        transport = network_transport(2, 5)
        self.assertEqual(transport(urllib.request.Request(base + "/redirect")).status, 302)
        rejected = transport(urllib.request.Request(base + "/items"))
        self.assertEqual((rejected.status, rejected.data), (400, b'{"errors":{"userId":["x"]}}'))
        # Nothing listens on port 1: a fixed URLError, never the address.
        with self.assertRaises(URLError) as caught:
            transport(urllib.request.Request("http://127.0.0.1:1/secret-path?api_key=k"))
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("127.0.0.1", str(caught.exception))


class _MirrorFixture:
    """Stateful transport exercising the real adapter's HTTP contract without touching a library."""

    def __init__(self, case: unittest.TestCase):
        self.case = case
        self.metadata: dict[str, str] = {}
        self.members: set[str] = set()
        self.creates = 0
        self.writes = 0
        self.fail_add = False
        self.lose_create_response = False
        self.server_id = "server-fixture"
        self.lock = threading.Lock()

    def configure(self, fail_add=False, lose_create_response=False):
        self.fail_add, self.lose_create_response = fail_add, lose_create_response

    def _item(self):
        return {"Id": "mirror", "Type": "BoxSet", "IsLocked": True, "Name": self.metadata.get("name", ""),
                "ProviderIds": {"PrimeTimeCollection": self.metadata["marker"]} if "marker" in self.metadata else {}}

    def transport(self, request):
        with self.lock:
            return self._respond(request)

    def _respond(self, request):
        import urllib.parse
        parts = urllib.parse.urlsplit(request.full_url)
        self.case.assertEqual(parts.hostname, "fixture.invalid")
        self.case.assertEqual(request.get_header("Authorization"), 'MediaBrowser Token="fixture-key"')
        path = urllib.parse.unquote(parts.path)
        query = dict(query_items(request))
        method = request.get_method()

        def ok(value, status=200):
            return result(status, json.dumps(value))

        if path == "/jf/System/Info/Public":
            return ok({"Id": self.server_id, "Version": "10.11.0"})
        if path == "/jf/Items" and query.get("parentId") == "mirror":
            return ok({"Items": [{"Id": m, "Name": m, "Type": "Movie"} for m in sorted(self.members)],
                       "TotalRecordCount": len(self.members)})
        if path == "/jf/Items":
            items = [self._item()] if self.metadata else []
            return ok({"Items": items, "TotalRecordCount": len(items)})
        if path == "/jf/Collections" and method == "POST":
            self.creates += 1
            self.metadata["name"] = query.get("name", "")
            if self.lose_create_response:
                self.lose_create_response = False
                raise ConfigurationError("fixture-key should never escape")
            return ok({"Id": "mirror"})
        if path == "/jf/Items/mirror" and method == "GET":
            return ok(self._item())
        if path == "/jf/Items/mirror" and method == "POST":
            body = json.loads(request.data)
            self.metadata["name"] = body.get("Name")
            marker = (body.get("ProviderIds") or {}).get("PrimeTimeCollection")
            if marker is None:
                self.metadata.pop("marker", None)
            else:
                self.metadata["marker"] = marker
            self.writes += 1
            return result(204)
        if path == "/jf/Collections/mirror/Items":
            ids = {part for part in query.get("ids", "").split(",") if part}
            if method == "POST":
                if self.fail_add:
                    return result(500)
                self.members |= ids
            elif method == "DELETE":
                self.members -= ids
            self.writes += 1
            return result(204)
        self.case.fail(f"Unexpected fixture request {method} {path}")


@requires("primetime.collections.collection_publishing")
class MirrorTests(unittest.TestCase):
    def test_jellyfin_mirror_recovers_retries_and_protects_ownership(self):
        from primetime.collections.collection_publishing import PublicationError
        fixture = _MirrorFixture(self)
        client = JellyfinClient(JellyfinConfiguration("http://fixture.invalid/jf", "fixture-key",
                                                      personal_account=PersonalAccount(user_id="user")),
                                fixture.transport)
        fixture.configure(lose_create_response=True)
        with self.assertRaises(ConfigurationError):
            client.mirror_collection("owned", None, "Movies", ["m1"])
        client.mirror_collection("owned", None, "Movies", ["m1"])
        self.assertEqual(fixture.creates, 1)
        self.assertEqual(fixture.members, {"m1"})
        fixture.configure(fail_add=True)
        with self.assertRaises(JellyfinError):
            client.mirror_collection("owned", "mirror", "Movies", ["m2"])
        self.assertEqual(fixture.members, {"m1"})  # failed addition never removes the old members
        fixture.configure()
        client.mirror_collection("owned", "mirror", "Renamed", ["m2"])
        self.assertEqual(fixture.members, {"m2"})
        self.assertEqual(fixture.metadata["name"], "Renamed · PrimeTime")
        before_repeat = fixture.writes
        client.mirror_collection("owned", "mirror", "Renamed", ["m2"])
        self.assertEqual(fixture.writes, before_repeat)  # no metadata webhook loop on an unchanged mirror
        fixture.metadata.pop("marker", None)
        writes = fixture.writes
        with self.assertRaises(PublicationError):
            client.mirror_collection("owned", "mirror", "Movies", [])
        self.assertEqual(fixture.writes, writes)

    def test_jellyfin_mirror_publishes_with_the_api_key_alone(self):
        fixture = _MirrorFixture(self)
        client = JellyfinClient(JellyfinConfiguration("http://fixture.invalid/jf", "fixture-key"), fixture.transport)
        client.mirror_collection("owned", None, "Movies", ["m1"])
        self.assertEqual(fixture.members, {"m1"})
        self.assertEqual(fixture.metadata["name"], "Movies · PrimeTime")

    def test_publishing_info_checks_the_server_family(self):
        from primetime.collections.collection_publishing import PublicationError
        fixture = _MirrorFixture(self)
        client = JellyfinClient(JellyfinConfiguration("http://fixture.invalid/jf", "fixture-key"), fixture.transport)
        info = client.collection_publishing_info()
        self.assertEqual((info.server_id, info.version, info.supported_kinds),
                         ("server-fixture", "10.11.0", {"movie", "series"}))
        fixture.server_id = ""
        with self.assertRaises(PublicationError):
            client.collection_publishing_info()


if __name__ == "__main__":
    unittest.main()
