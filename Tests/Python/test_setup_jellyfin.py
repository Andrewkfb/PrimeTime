"""Port of the `SetupTests.swift` cases that exercise the Jellyfin clients, the library connection test, sync without a
personal account and `PersonalDataCache` (the credential and configuration cases are in `test_setup.py`)."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.parse

from primetime.configuration import JellyfinConfiguration
from primetime.providers.credential_store import PersonalAccount
from primetime.providers.jellyfin_client import JellyfinClient
from primetime.providers.jellyfin_setup_client import JellyfinSetupClient, same_jellyfin_id
from primetime.sync.library_sync import LibrarySync
from primetime.sync.personal_data_cache import PersonalDataCache
from primetime.web import HTTPError
from support import RunningServer, test_database
from support_library import library_router, library_services, requires, result


class FakeJellyfin:
    """A tiny in-memory Jellyfin: two users (one admin), API keys, and sign-in. Records every call."""

    admin_id, kid_id = "aaaa1111", "bbbb2222"

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[tuple[str, str, str | None, str]] = []
        self.keys: list[tuple[str, str]] = [("old-key", "Other")]
        self.sessions: dict[str, tuple[str, bool]] = {}
        self.counter = 0

    def paths(self, method: str) -> list[str]:
        with self.lock:
            return [path for m, path, _, _ in self.calls if m == method]

    @property
    def created_key(self) -> str | None:
        with self.lock:
            return next((token for token, app in reversed(self.keys) if app == "PrimeTime"), None)

    def transport(self, request):
        with self.lock:
            return self._respond(request)

    def _respond(self, request):
        parts = urllib.parse.urlsplit(request.full_url)
        path, method = parts.path, request.get_method()
        body = (request.data or b"").decode()
        authorization = request.get_header("Authorization")
        self.calls.append((method, path + (("?" + parts.query) if parts.query else ""), authorization, body))
        token = None
        if authorization and 'Token="' in authorization:
            token = authorization.split('Token="', 1)[1].split('"', 1)[0]
        is_admin = token is not None and (any(key == token for key, _ in self.keys)
                                          or self.sessions.get(token, ("", False))[1])

        def reply(status, value=None):
            return result(status, json.dumps(value) if value is not None else b"")

        if (method, path) == ("POST", "/Users/AuthenticateByName"):
            fields = json.loads(body or "{}")
            accounts = {"admin": ("adminpw", self.admin_id, True), "kid": ("kidpw", self.kid_id, False)}
            account = accounts.get(fields.get("Username"))
            if account is None or account[0] != fields.get("Pw"):
                return reply(401)
            self.counter += 1
            access = f"session-{self.counter}"
            self.sessions[access] = (account[1], account[2])
            return reply(200, {"AccessToken": access, "User": {"Id": account[1], "Name": fields["Username"],
                                                               "Policy": {"IsAdministrator": account[2]}}})
        if (method, path) == ("POST", "/Sessions/Logout"):
            self.sessions.pop(token, None)
            return reply(204)
        if (method, path) == ("GET", "/Auth/Keys"):
            if not is_admin:
                return reply(403)
            return reply(200, {"Items": [{"AccessToken": key, "AppName": app} for key, app in self.keys]})
        if (method, path) == ("POST", "/Auth/Keys"):
            if not is_admin:
                return reply(403)
            self.counter += 1
            self.keys.append((f"new-key-{self.counter}", "PrimeTime"))
            return reply(204)
        if (method, path) == ("GET", "/System/Info"):
            return reply(200, {"Version": "10.10.0"}) if is_admin else reply(401)
        if (method, path) == ("GET", "/Users"):
            if not is_admin:
                return reply(401)
            return reply(200, [{"Id": self.admin_id, "Name": "admin", "Policy": {"IsAdministrator": True}},
                               {"Id": self.kid_id, "Name": "kid", "Policy": {"IsAdministrator": False}},
                               {"Id": "cccc3333", "Name": "off", "Policy": {"IsAdministrator": False,
                                                                           "IsDisabled": True}}])
        if (method, path) == ("GET", f"/Users/{self.kid_id}"):
            return reply(200, {"Id": self.kid_id, "Name": "kid"}) if is_admin else reply(401)
        if (method, path) == ("GET", "/Library/VirtualFolders"):
            return reply(200, [{"ItemId": "library", "Name": "Movies", "CollectionType": "movies",
                                "Locations": ["/media"]}]) if is_admin else reply(401)
        if (method, path) == ("GET", "/Items"):
            if not is_admin:
                return reply(401)
            query = urllib.parse.parse_qs(parts.query)
            library = query.get("parentId") == ["library"]
            user_id = (query.get("userId") or [None])[0]
            movies = [{"Id": "movie", "Name": "Example", "Type": "Movie", "Path": "/media/example.mp4",
                       "RunTimeTicks": 600_000_000, "UserData": {"IsFavorite": True, "Played": user_id == self.kid_id}}]
            return reply(200, {"Items": movies if library else [], "TotalRecordCount": 1 if library else 0})
        return reply(404)


CONNECTED_URL = "http://nas:8096"


class SetupClientTests(unittest.TestCase):
    def test_admin_sign_in_creates_an_api_key_and_never_keeps_the_password(self):
        jellyfin = FakeJellyfin()
        client = JellyfinSetupClient(CONNECTED_URL, jellyfin.transport)
        account = client.authenticate("admin", "adminpw", rejected="Wrong")
        self.assertTrue(account.is_administrator)
        self.assertNotIn("session", repr(account))
        key = client.create_api_key(account.token)
        self.assertEqual(key, jellyfin.created_key)
        self.assertIn(("POST", "/Auth/Keys?app=PrimeTime"), [(m, p) for m, p, _, _ in jellyfin.calls])
        client.validate(key)
        client.logout(account.token)
        self.assertNotIn(account.token, jellyfin.sessions)
        sign_in = next(call for call in jellyfin.calls if call[1] == "/Users/AuthenticateByName")
        self.assertEqual(json.loads(sign_in[3]), {"Username": "admin", "Pw": "adminpw"})
        self.assertTrue(sign_in[2].startswith('MediaBrowser Client="PrimeTime"'))
        users = client.users(key)
        self.assertEqual([(u.id, u.is_administrator, u.is_disabled) for u in users],
                         [("aaaa1111", True, False), ("bbbb2222", False, False), ("cccc3333", False, True)])
        self.assertEqual(client.user_name("bbbb2222", key), "kid")
        self.assertIsNone(client.user_name("nobody", key))

    def test_connect_rejects_non_admins_bad_passwords_and_bad_keys(self):
        client = JellyfinSetupClient(CONNECTED_URL, FakeJellyfin().transport)
        with self.assertRaises(HTTPError) as caught:
            client.authenticate("admin", "wrong", rejected="That password didn't work.")
        self.assertEqual((caught.exception.status, caught.exception.message), (401, "That password didn't work."))
        kid = client.authenticate("kid", "kidpw", rejected="x")
        self.assertFalse(kid.is_administrator)
        with self.assertRaises(HTTPError) as caught:
            client.create_api_key(kid.token)
        self.assertEqual((caught.exception.status, caught.exception.message),
                         (403, "That account isn't a Jellyfin administrator."))
        with self.assertRaises(HTTPError) as caught:
            client.validate("bogus")
        self.assertEqual((caught.exception.status, caught.exception.message), (401, "Jellyfin rejected that API key."))
        with self.assertRaises(HTTPError) as caught:
            client.users("bogus")
        self.assertEqual(caught.exception.status, 401)

    def test_unreachable_jellyfin_gives_a_generic_message(self):
        def transport(_):
            raise ConnectionRefusedError("http://secret-host:8096 refused")

        client = JellyfinSetupClient("http://secret-host:8096", transport)
        with self.assertRaises(HTTPError) as caught:
            client.authenticate("admin", "adminpw", rejected="x")
        self.assertEqual((caught.exception.status, caught.exception.message),
                         (400, "Couldn't reach Jellyfin at that address."))
        unexpected = JellyfinSetupClient(CONNECTED_URL, lambda _: result(200, "<html>"))
        with self.assertRaises(HTTPError) as caught:
            unexpected.authenticate("admin", "adminpw", rejected="x")
        self.assertEqual(caught.exception.message, JellyfinSetupClient.unexpected)
        client.logout("token")  # best effort, never raises

    def test_same_jellyfin_id(self):
        self.assertTrue(same_jellyfin_id("AAAA-1111", "aaaa1111"))


def saved_client(jellyfin: FakeJellyfin, key: str = "old-key", user_id: str | None = None) -> JellyfinClient:
    account = PersonalAccount(user_id=user_id) if user_id is not None else None
    return JellyfinClient(JellyfinConfiguration(CONNECTED_URL, key, personal_account=account), jellyfin.transport)


class SavedConnectionTests(unittest.TestCase):
    def test_saved_web_connection_can_sync_without_personal_data(self):
        jellyfin = FakeJellyfin()
        db = test_database()
        sync = LibrarySync(db, saved_client(jellyfin))
        sync.run_full("test")
        self.assertIsNotNone(sync.status.lastSuccessAt, sync.status.error)
        self.assertEqual(db.query("SELECT title FROM items WHERE provider_id = 'movie'")[0].string("title"), "Example")
        requests = jellyfin.paths("GET")
        item_requests = [path for path in requests if path.startswith("/Items?")]
        self.assertNotIn("/Users", requests)
        self.assertTrue(item_requests)
        self.assertTrue(all("enableUserData=false" in path and "userId=" not in path for path in item_requests))
        self.assertEqual(jellyfin.paths("POST"), [])
        item = db.query("SELECT favorite, played FROM items WHERE provider_id = 'movie'")[0]
        self.assertEqual((item.bool("favorite"), item.bool("played")), (False, False))

    @requires("primetime.core.library")
    def test_connection_test_accepts_a_connection_without_an_account_and_rejects_invalid_keys(self):
        for key, ok, failure in [("old-key", True, None), ("invalid", False, "credentials")]:
            services = library_services(test_database(), saved_client(FakeJellyfin(), key=key))
            body = RunningServer(self, library_router(services)).request("GET", "/api/library/test").json()
            self.assertEqual((body["ok"], body.get("failure")), (ok, failure))
            if ok:
                self.assertEqual([library["name"] for library in body["libraries"]], ["Movies"])

    @requires("primetime.core.library")
    def test_connection_test_never_leaks_upstream_details(self):
        def failing(_):
            raise ValueError("test-secret http://private-nas/media")

        def unreachable(_):
            raise ConnectionRefusedError("http://private-nas refused")

        from primetime.providers.jellyfin_client import URLError

        def lost(_):
            raise URLError(URLError.cannot_connect_to_host)

        # Only a `URLError` (what the network transport raises) counts as unreachable, as in Swift.
        for transport, failure in [(failing, None), (unreachable, None), (lost, "unreachable")]:
            client = JellyfinClient(JellyfinConfiguration("http://private-nas", "test-secret"), transport)
            response = RunningServer(self, library_router(library_services(test_database(), client))).request(
                "GET", "/api/library/test")
            self.assertNotIn("test-secret", response.text)
            self.assertNotIn("private-nas", response.text)
            self.assertEqual(response.json().get("failure"), failure)

    def test_switching_personal_accounts_clears_previous_values_and_reenables_matches_after_full_sync(self):
        jellyfin = FakeJellyfin()
        db = test_database()
        cache = PersonalDataCache(db)
        initial = saved_client(jellyfin, user_id="bbbb2222")
        cache.prepare(initial.configuration)
        LibrarySync(db, initial).run_full("test")
        db.run("UPDATE items SET favorited_at = '2000-01-01T00:00:00Z' WHERE favorite = 1")
        row = db.query("SELECT favorite, played FROM items")[0]
        self.assertEqual((row.bool("favorite"), row.bool("played")), (True, True))

        admin = JellyfinConfiguration(CONNECTED_URL, "old-key", personal_account=PersonalAccount(user_id="aaaa1111"))
        cache.prepare(admin)
        self.assertIs(cache.state(), PersonalDataCache.State.pending)
        self.assertEqual(db.query("SELECT id FROM items WHERE favorite = 1 OR played = 1 OR favorited_at IS NOT NULL"),
                         [])
        LibrarySync(db, JellyfinClient(admin, jellyfin.transport)).run_full("reconnect")
        self.assertIs(cache.state(), PersonalDataCache.State.ready)
        selected = db.query("SELECT favorite, played, favorited_at FROM items")[0]
        self.assertEqual((selected.bool("favorite"), selected.bool("played")), (True, False))
        self.assertNotEqual(selected.string("favorited_at"), "2000-01-01T00:00:00Z")

        cache.prepare(JellyfinConfiguration(CONNECTED_URL, "old-key", personal_account=PersonalAccount()))
        self.assertIs(cache.state(), PersonalDataCache.State.none)
        self.assertEqual(db.query("SELECT value FROM settings WHERE key = 'jellyfinPersonalDataScope'")[0]
                         .string("value"), "none")

    @requires("primetime.rules.rule_engine", "primetime.rules.rule_expression", "primetime.rules.smart_rule")
    def test_pending_personal_data_never_matches_rules(self):
        """The rule half of `switchingPersonalAccountsClearsPreviousValuesAndReenablesMatchesAfterFullSync`."""
        from primetime.rules.rule_engine import RuleIndex
        from primetime.rules.rule_expression import RuleExpression
        from primetime.rules.smart_rule import RuleItemType
        jellyfin = FakeJellyfin()
        db = test_database()
        cache = PersonalDataCache(db)
        initial = saved_client(jellyfin, user_id="bbbb2222")
        cache.prepare(initial.configuration)
        LibrarySync(db, initial).run_full("test")
        admin = JellyfinConfiguration(CONNECTED_URL, "old-key", personal_account=PersonalAccount(user_id="aaaa1111"))
        cache.prepare(admin)
        favorite = RuleExpression.parse("FAVORITE")
        negative = RuleExpression.parse("NOT (FAVORITE OR WATCHED)", allow_retired=True)
        pending = RuleIndex.load(db)
        self.assertEqual(len(pending.evaluate(favorite, types=[RuleItemType.movie])), 0)
        self.assertEqual(len(pending.evaluate(negative, types=[RuleItemType.movie])), 0)
        self.assertEqual(len(pending.evaluate(RuleExpression.parse('NOT FAVORITE OR TITLE "=Example"'),
                                              types=[RuleItemType.movie])), 1)
        LibrarySync(db, JellyfinClient(admin, jellyfin.transport)).run_full("reconnect")
        self.assertEqual(len(RuleIndex.load(db).evaluate(favorite, types=[RuleItemType.movie])), 1)
        cache.prepare(JellyfinConfiguration(CONNECTED_URL, "old-key", personal_account=PersonalAccount()))
        self.assertEqual(len(RuleIndex.load(db).evaluate(negative, types=[RuleItemType.movie])), 0)

    def test_personal_data_scope_matches_swift(self):
        db = test_database()
        cache = PersonalDataCache(db)
        self.assertIs(cache.state(), PersonalDataCache.State.ready)  # databases from before account tracking
        cache.prepare(JellyfinConfiguration(CONNECTED_URL, "k", personal_account=PersonalAccount(user_id="AB-CD")))
        value = db.query("SELECT value FROM settings WHERE key = 'jellyfinPersonalDataScope'")[0].string("value")
        self.assertEqual(value, "pending\nhttp://nas:8096\nabcd")
        cache.complete_full_sync()
        self.assertIs(cache.state(), PersonalDataCache.State.ready)
        inherited = test_database()
        PersonalDataCache(inherited).prepare(JellyfinConfiguration(
            CONNECTED_URL, "k", personal_account=PersonalAccount(user_id="u1"), previous_user_id="u1"))
        self.assertIs(PersonalDataCache(inherited).state(), PersonalDataCache.State.ready)


if __name__ == "__main__":
    unittest.main()
