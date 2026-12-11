"""Port of the credential store, configuration precedence, setup route, reload signal and backup cases in
`SetupTests.swift` (the Jellyfin client cases are in `test_setup_jellyfin.py`)."""
from __future__ import annotations

import json
import os
import stat
import threading
import time
import unittest

from primetime.configuration import ConfigurationError, JellyfinSource, ServerConfiguration
from primetime.database.sqlite import Database
from primetime.operations.backup import Backups
from primetime.providers.credential_store import CredentialStore, PersonalAccount, SavedCredentials
from primetime import swiftjson
from primetime.app import AppServices, make_router
from primetime.operations.setup_routes import ReloadSignal
from primetime.providers.jellyfin_client import JellyfinClient
from primetime.sync.personal_data_cache import PersonalDataCache
from support import RunningServer, scratch, test_database
from test_setup_jellyfin import FakeJellyfin


def write(path: str, contents: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(contents)


class CredentialStoreTests(unittest.TestCase):
    def test_credential_store_round_trips_with_private_permissions_and_survives_corruption(self):
        root = scratch(self)
        directory = os.path.join(root, "nested/config")  # created on demand
        store = CredentialStore(directory)
        self.assertIsNone(store.load())
        store.clear()  # missing file is fine
        first = SavedCredentials(url="http://nas:8096", api_key="k1")
        store.save(first)
        self.assertEqual(store.load(), first)
        self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)

        def change(current):
            self.assertIsNotNone(current)
            current.personal_account = PersonalAccount(user_id="bbbb2222", name="kid")
            return current
        store.update(change)
        self.assertEqual(store.load().personal_account.user_id, "bbbb2222")
        self.assertEqual(store.load().api_key, "k1")
        self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
        # No temp files are left behind.
        self.assertEqual(os.listdir(directory), ["credentials.json"])
        # Corrupt, empty, wrong-shape and oversized files mean "not connected", not a crash.
        for contents in ["{not json", "", '{"url":"","apiKey":""}', '{"apiKey":"k"}', "x" * 100_000,
                         '{"url":"u","apiKey":5}', '{"url":"u","apiKey":"k","userID":7}', "[]"]:
            write(store.path, contents)
            self.assertIsNone(store.load())
        store.update(lambda _: None)
        self.assertFalse(os.path.exists(store.path))

    def test_file_format_matches_swift(self):
        store = CredentialStore(scratch(self))
        store.save(SavedCredentials(url="http://nas:8096/jf", api_key="k",
                                    personal_account=PersonalAccount(user_id="aaaa1111", name=None)))
        with open(store.path, "rb") as handle:
            self.assertEqual(handle.read(), b'{"url":"http:\\/\\/nas:8096\\/jf","apiKey":"k","personalAccount":{"userID":"aaaa1111"}}')
        # Written by Swift's JSONEncoder (key order differs between runs there).
        write(store.path, '{"apiKey":"fixture-key","url":"http:\\/\\/fixture.invalid:8096\\/jf","personalAccount":{"userID":"bbbb2222"}}')
        loaded = store.load()
        self.assertEqual((loaded.url, loaded.api_key, loaded.personal_account), (
            "http://fixture.invalid:8096/jf", "fixture-key", PersonalAccount(user_id="bbbb2222")))
        self.assertNotIn("fixture-key", repr(loaded))

    def test_save_failures_never_expose_contents(self):
        root = scratch(self)
        os.chmod(root, 0o500)
        self.addCleanup(os.chmod, root, 0o700)
        with self.assertRaises(ConfigurationError) as caught:
            CredentialStore(root).save(SavedCredentials(url="http://nas", api_key="very-secret"))
        self.assertEqual(str(caught.exception), "Cannot save the Jellyfin credentials.")


class ConfigurationPrecedenceTests(unittest.TestCase):
    def test_environment_overrides_saved_credentials(self):
        root = scratch(self)
        store = CredentialStore(root)
        # A retired token, even one that used to make the file invalid, is ignored.
        older = ('{"url":"http://saved:8096","apiKey":"saved-key","userID":"bbbb2222","playbackToken":"saved-key",'
                 '"viewerName":"kid"}')
        write(store.path, older)
        base = {"PRIMETIME_CONFIG_DIR": root}

        saved = ServerConfiguration(environment=base, load_saved_credentials=True)
        self.assertEqual(saved.jellyfin_source, JellyfinSource.saved)
        self.assertEqual(saved.jellyfin.base_url, "http://saved:8096")
        self.assertEqual(saved.jellyfin.api_key, "saved-key")
        self.assertEqual(saved.jellyfin.personal_account, PersonalAccount(user_id="bbbb2222", name="kid"))
        self.assertTrue(saved.jellyfin.inherits_personal_data)
        db = test_database()
        PersonalDataCache(db).prepare(saved.jellyfin)
        self.assertIs(PersonalDataCache(db).state(), PersonalDataCache.State.ready)
        upgraded = store.load()
        store.save(upgraded)
        with open(store.path, encoding="utf-8") as handle:
            persisted = handle.read()
        self.assertNotIn("playbackToken", persisted)
        self.assertNotIn("viewerName", persisted)
        self.assertEqual(store.load().configuration().personal_user_id, "bbbb2222")

        # An explicit no-account selection takes precedence over the previous identity.
        write(store.path, '{"url":"http://saved:8096","apiKey":"saved-key","userID":"bbbb2222","personalAccount":{}}')
        self.assertIsNone(ServerConfiguration(environment=base, load_saved_credentials=True).jellyfin.personal_user_id)

        environment = ServerConfiguration(
            environment={**base, "JELLYFIN_URL": "http://env:8096", "JELLYFIN_API_KEY": "env-key"},
            load_saved_credentials=True)
        self.assertEqual(environment.jellyfin_source, JellyfinSource.environment)
        self.assertEqual(environment.jellyfin.base_url, "http://env:8096")
        self.assertEqual(environment.jellyfin.api_key, "env-key")
        self.assertIsNone(environment.jellyfin.personal_user_id)
        previous_environment = {"JELLYFIN_URL": "http://env:8096", "JELLYFIN_API_KEY": "env-key",
                                "JELLYFIN_USER_ID": "bbbb2222"}
        for setting, account in [({}, "bbbb2222"), ({"JELLYFIN_PERSONAL_USER_ID": "aaaa1111"}, "aaaa1111"),
                                 ({"JELLYFIN_PERSONAL_USER_ID": ""}, None)]:
            config = ServerConfiguration(environment={**previous_environment, **setting})
            self.assertEqual(config.jellyfin.inherits_personal_data, account == "bbbb2222")
            self.assertEqual(config.jellyfin.personal_user_id, account)
        # The environment's own validation, including its error for partial configuration, is unchanged.
        with self.assertRaises(ConfigurationError):
            ServerConfiguration(environment={**base, "JELLYFIN_URL": "http://env:8096"}, load_saved_credentials=True)

        # Saved credentials are only read when asked for, and a bad file or bad values are "not connected".
        self.assertEqual(ServerConfiguration(environment=base).jellyfin_source, JellyfinSource.none)
        write(store.path, "{broken")
        corrupt = ServerConfiguration(environment=base, load_saved_credentials=True)
        self.assertIsNone(corrupt.jellyfin)
        self.assertEqual(corrupt.jellyfin_source, JellyfinSource.none)
        store.save(SavedCredentials(url="ftp://nas", api_key="k"))
        self.assertEqual(ServerConfiguration(environment=base, load_saved_credentials=True).jellyfin_source,
                         JellyfinSource.none)


class BackupCredentialTests(unittest.TestCase):
    def test_backups_never_contain_credentials(self):
        root = scratch(self)
        store = CredentialStore(root)
        write(store.path, '{"url":"http://nas:8096","apiKey":"backup-secret-key","userID":"u",'
                          '"playbackToken":"backup-secret-token"}')
        db = Database(":memory:")
        db.migrate()
        backup = Backups.export(db, root)
        archive = json.loads(backup)
        self.assertEqual([file["path"] for file in archive["files"]], ["primetime.sqlite"])
        text = backup.decode("utf-8")
        self.assertNotIn("backup-secret", text)
        self.assertNotIn("credentials", text)
        self.assertFalse(Backups.valid_path("credentials.json"))
        self.assertNotIn("credentials.json", Backups.state_names)
        self.assertEqual(swiftjson.loads(backup)["formatVersion"], 1)


# MARK: Setup routes

SETUP = {"X-PrimeTime-Setup": "1"}
CONNECTED = SavedCredentials(url="http://nas:8096", api_key="old-key")


class ReloadCounter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value = 0

    @property
    def count(self) -> int:
        with self._lock:
            return self._value

    def hit(self) -> None:
        with self._lock:
            self._value += 1

    def wait_for_reload(self) -> bool:
        for _ in range(200):
            if self.count > 0:
                return True
            time.sleep(0.01)
        return False


class SetupFixture:
    """Swift `SetupFixture`: `saved` makes the services look as if they were started from those credentials."""

    def __init__(self, case: unittest.TestCase, saved: SavedCredentials | None = None,
                 source: JellyfinSource | None = None):
        self.root = scratch(case)
        self.store = CredentialStore(self.root)
        self.jellyfin = FakeJellyfin()
        self.reloads = ReloadCounter()
        if saved is not None:
            self.store.save(saved)
        provider = JellyfinClient(saved.configuration(), self.jellyfin.transport) if saved is not None else None
        self.services = AppServices(db=test_database(), provider=provider, config_directory=self.root)
        self.services.credentials = self.store
        self.services.jellyfin_source = source or (JellyfinSource.none if saved is None else JellyfinSource.saved)
        self.services.setup_transport = self.jellyfin.transport
        self.services.reload_delay = 0.001
        self.services.reload = self.reloads.hit
        self.case = case

    def server(self) -> RunningServer:
        return RunningServer(self.case, make_router(self.services))

    def read_file(self) -> str:
        with open(self.store.path, encoding="utf-8") as handle:
            return handle.read()


class SetupRouteTests(unittest.TestCase):
    def test_admin_sign_in_creates_an_api_key_and_never_keeps_the_password(self):
        fixture = SetupFixture(self)
        response = fixture.server().request(
            "POST", "/api/setup/jellyfin", '{"url":" http://nas:8096/ ","username":"admin","password":"adminpw"}', SETUP)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.text, '{"ok":true,"restarting":true}')
        key = fixture.jellyfin.created_key
        saved = fixture.store.load()
        self.assertIsNotNone(key)
        self.assertEqual(saved.api_key, key)
        self.assertNotEqual(saved.api_key, "old-key")
        self.assertEqual(saved.url, "http://nas:8096/")
        self.assertIsNone(saved.personal_account)
        self.assertNotIn("adminpw", fixture.read_file())
        # The key is the new one, the password went only to Jellyfin, and the admin session was logged out.
        self.assertEqual(fixture.jellyfin.paths("POST"),
                         ["/Users/AuthenticateByName", "/Auth/Keys?app=PrimeTime", "/Sessions/Logout"])
        login = fixture.jellyfin.calls[0]
        self.assertEqual(login[2], 'MediaBrowser Client="PrimeTime", Device="PrimeTime Server", '
                                   'DeviceId="primetime-server", Version="0.5"')
        self.assertIn("adminpw", login[3])
        self.assertIn('"Username":"admin"', login[3])
        self.assertTrue(all("adminpw" not in call[3] for call in fixture.jellyfin.calls[1:]))
        self.assertTrue(fixture.reloads.wait_for_reload())

    def test_connect_rejects_non_admins_bad_passwords_and_bad_addresses(self):
        fixture = SetupFixture(self)
        server = fixture.server()
        response = server.request("POST", "/api/setup/jellyfin",
                                  '{"url":"http://nas:8096","username":"kid","password":"kidpw"}', SETUP)
        self.assertEqual(response.status, 403)
        self.assertIn("isn't a Jellyfin administrator", response.text)
        response = server.request("POST", "/api/setup/jellyfin",
                                  '{"url":"http://nas:8096","username":"admin","password":"wrong"}', SETUP)
        self.assertEqual(response.status, 401)
        self.assertIn("Jellyfin rejected that username or password.", response.text)
        self.assertNotIn("wrong", response.text)
        self.assertNotIn("nas", response.text)
        for address in ["file:///tmp/x", "http://user:pw@nas", "http://nas?api_key=x", "not a url", ""]:
            body = '{"url":"%s","username":"admin","password":"adminpw"}' % address
            self.assertEqual(server.request("POST", "/api/setup/jellyfin", body, SETUP).status, 400, address)
        self.assertEqual(server.request("POST", "/api/setup/jellyfin", '{"url":"http://nas:8096"}', SETUP).status, 400)
        # The non-admin session is closed again, nothing was created or saved, and nothing reloaded.
        self.assertIsNone(fixture.jellyfin.created_key)
        self.assertEqual(fixture.jellyfin.paths("POST").count("/Sessions/Logout"), 1)
        self.assertIsNone(fixture.store.load())
        self.assertEqual(fixture.reloads.count, 0)

    def test_connect_with_an_api_key_validates_it_first(self):
        fixture = SetupFixture(self)
        server = fixture.server()
        response = server.request("POST", "/api/setup/jellyfin", '{"url":"http://nas:8096","apiKey":"bogus-key"}',
                                  SETUP)
        self.assertEqual(response.status, 401)
        self.assertIn("Jellyfin rejected that API key.", response.text)
        self.assertNotIn("bogus-key", response.text)
        self.assertIsNone(fixture.store.load())
        response = server.request("POST", "/api/setup/jellyfin", '{"url":"http://nas:8096","apiKey":"old-key"}', SETUP)
        self.assertEqual(response.status, 200)
        self.assertEqual(fixture.store.load(), SavedCredentials(url="http://nas:8096", api_key="old-key"))
        probe = fixture.jellyfin.calls[-1]
        self.assertEqual((probe[1], probe[2]), ("/System/Info", 'MediaBrowser Token="old-key"'))
        self.assertTrue(fixture.reloads.wait_for_reload())

    def test_unreachable_jellyfin_gives_a_generic_message(self):
        fixture = SetupFixture(self)

        def refused(_):
            raise ConfigurationError("secret-host.internal 10.0.0.9 refused")
        fixture.services.setup_transport = refused
        response = fixture.server().request(
            "POST", "/api/setup/jellyfin",
            '{"url":"http://secret-host.internal:8096","username":"admin","password":"adminpw"}', SETUP)
        self.assertEqual(response.status, 400)
        self.assertIn("Couldn't reach Jellyfin at that address.", response.text)
        self.assertNotIn("secret-host", response.text)
        self.assertNotIn("10.0.0.9", response.text)

    def test_connecting_again_clears_the_personal_account(self):
        fixture = SetupFixture(self, saved=SavedCredentials(url="http://nas:8096", api_key="old-key",
                                                            personal_account=PersonalAccount("bbbb2222", "kid")))
        response = fixture.server().request("POST", "/api/setup/jellyfin",
                                            '{"url":"http://other:8096","apiKey":"old-key"}', SETUP)
        self.assertEqual(response.status, 200)
        saved = fixture.store.load()
        self.assertEqual(saved.url, "http://other:8096")
        self.assertIsNone(saved.personal_account)

    def test_status_never_leaks_secrets(self):
        fixture = SetupFixture(self, saved=SavedCredentials(url="http://nas:8096", api_key="very-secret-key",
                                                            personal_account=PersonalAccount("bbbb2222", "kid")))
        response = fixture.server().request("GET", "/api/setup/jellyfin")
        self.assertEqual(response.status, 200)
        self.assertNotIn("very-secret", response.text)
        self.assertEqual(response.json(), {"source": "saved", "url": "http://nas:8096", "apiKeySaved": True,
                                           "personalUserId": "bbbb2222", "personalName": "kid",
                                           "personalDataState": "ready"})
        empty = SetupFixture(self).server().request("GET", "/api/setup/jellyfin")
        self.assertEqual(empty.text, '{"source":"none","url":null,"apiKeySaved":false,"personalUserId":null,'
                                     '"personalName":null,"personalDataState":"none"}')

    def test_status_looks_up_a_missing_account_name(self):
        fixture = SetupFixture(self, saved=SavedCredentials(url="http://nas:8096", api_key="old-key",
                                                            personal_account=PersonalAccount("bbbb2222")))
        PersonalDataCache(fixture.services.db).prepare(fixture.services.provider.configuration)
        body = fixture.server().request("GET", "/api/setup/jellyfin").json()
        self.assertEqual((body["personalName"], body["personalDataState"]), ("kid", "pending"))

    def test_users_lists_enabled_accounts_by_name(self):
        fixture = SetupFixture(self, saved=CONNECTED)
        response = fixture.server().request("GET", "/api/setup/jellyfin/users")
        self.assertEqual(response.json(), {"users": [{"id": "aaaa1111", "name": "admin", "isAdministrator": True},
                                                     {"id": "bbbb2222", "name": "kid", "isAdministrator": False}]})
        unconfigured = SetupFixture(self).server().request("GET", "/api/setup/jellyfin/users")
        self.assertEqual(unconfigured.status, 503)
        self.assertIn("Jellyfin is not connected. Open Channels or Library", unconfigured.text)

    def test_forgetting_credentials_removes_the_file_and_reloads(self):
        fixture = SetupFixture(self, saved=CONNECTED)
        response = fixture.server().request("DELETE", "/api/setup/jellyfin", headers=SETUP)
        self.assertEqual(response.status, 200)
        self.assertIn('"restarting":true', response.text)
        self.assertFalse(os.path.exists(fixture.store.path))
        self.assertTrue(fixture.reloads.wait_for_reload())
        # With nothing connected it is a no-op that doesn't reload.
        none = SetupFixture(self)
        response = none.server().request("DELETE", "/api/setup/jellyfin", headers=SETUP)
        self.assertEqual(response.status, 200)
        self.assertIn('"restarting":false', response.text)
        time.sleep(0.05)
        self.assertEqual(none.reloads.count, 0)

    def test_changes_need_the_setup_header(self):
        fixture = SetupFixture(self, saved=CONNECTED)
        server = fixture.server()
        for path, method, body in [
                ("/api/setup/jellyfin", "POST", '{"url":"http://nas:8096","username":"admin","password":"adminpw"}'),
                ("/api/setup/jellyfin/personal-account", "PUT", '{"userId":"aaaa1111"}'),
                ("/api/setup/jellyfin", "DELETE", "")]:
            self.assertEqual(server.request(method, path, body).status, 403)
            # A wrong value is no better than none; a text/plain form post carries neither.
            self.assertEqual(server.request(method, path, body, {"X-PrimeTime-Setup": "0",
                                                                 "Content-Type": "text/plain"}).status, 403)
        self.assertEqual(fixture.store.load(), CONNECTED)
        self.assertEqual(fixture.jellyfin.calls, [])
        self.assertEqual(fixture.reloads.count, 0)

    def test_environment_configuration_cannot_be_changed_from_the_web_ui(self):
        fixture = SetupFixture(self, saved=CONNECTED, source=JellyfinSource.environment)
        server = fixture.server()
        for path, method, body in [("/api/setup/jellyfin", "POST", '{"url":"http://nas:8096","apiKey":"x"}'),
                                   ("/api/setup/jellyfin/personal-account", "PUT", '{"userId":null}'),
                                   ("/api/setup/jellyfin", "DELETE", "")]:
            response = server.request(method, path, body, SETUP)
            self.assertEqual(response.status, 409)
            self.assertIn("Jellyfin is configured with environment variables on the container. Change them there.",
                          response.text)
        response = server.request("GET", "/api/setup/jellyfin")
        self.assertEqual(response.status, 200)
        self.assertEqual((response.json()["source"], response.json()["apiKeySaved"]), ("environment", False))
        self.assertNotIn("old-key", response.text)
        self.assertEqual(fixture.store.load(), CONNECTED)  # the file is untouched
        self.assertEqual(fixture.reloads.count, 0)

    def test_unconfigured_errors_point_to_channels_and_library(self):
        response = RunningServer(self, make_router(AppServices(db=test_database()))).request("GET", "/jellyfin/ping")
        self.assertEqual(response.status, 503)
        self.assertIn("Jellyfin is not connected. Open Channels or Library to connect Jellyfin (or set JELLYFIN_URL "
                      "and JELLYFIN_API_KEY on the container).", response.text)

    def test_saved_web_connection_can_read_and_sync_without_personal_data(self):
        fixture = SetupFixture(self, saved=CONNECTED)
        result = fixture.server().request("GET", "/api/library/test").json()
        self.assertTrue(result["ok"])
        self.assertEqual([library["name"] for library in result["libraries"]], ["Movies"])
        fixture.services.sync.run_full("test")
        self.assertIsNotNone(fixture.services.sync.status.lastSuccessAt)
        self.assertEqual(fixture.services.db.query("SELECT title FROM items WHERE provider_id = 'movie'")[0]
                         .string("title"), "Example")
        requests = fixture.jellyfin.paths("GET")
        item_requests = [path for path in requests if path.startswith("/Items?")]
        self.assertNotIn("/Users", requests)
        self.assertTrue(item_requests)
        self.assertTrue(all("enableUserData=false" in path and "userId=" not in path for path in item_requests))
        self.assertEqual(fixture.jellyfin.paths("POST"), [])

    def test_connection_test_accepts_environment_connection_without_an_account_and_rejects_invalid_keys(self):
        invalid = SetupFixture(self, saved=SavedCredentials(url=CONNECTED.url, api_key="invalid"))
        environment = SetupFixture(self, saved=CONNECTED, source=JellyfinSource.environment)
        for fixture, failure in [(invalid, "credentials"), (environment, None)]:
            response = fixture.server().request("GET", "/api/library/test")
            self.assertEqual(response.status, 200)
            self.assertEqual((response.json()["ok"], response.json().get("failure")), (failure is None, failure))
        environment.services.sync.run_full("test")
        self.assertIsNotNone(environment.services.sync.status.lastSuccessAt)
        self.assertNotIn("/Users", environment.jellyfin.paths("GET"))
        item = environment.services.db.query("SELECT favorite, played FROM items WHERE provider_id = 'movie'")[0]
        self.assertEqual((item.bool("favorite"), item.bool("played")), (False, False))

    def test_personal_account_selection_accepts_an_admin_and_keeps_the_connection(self):
        original = SavedCredentials(url=CONNECTED.url, api_key=CONNECTED.api_key,
                                    personal_account=PersonalAccount("bbbb2222", "kid"))
        fixture = SetupFixture(self, saved=original)
        server = fixture.server()
        for unavailable in ["cccc3333", "dddd4444"]:
            self.assertEqual(server.request("PUT", "/api/setup/jellyfin/personal-account",
                                            '{"userId":"%s"}' % unavailable, SETUP).status, 400)
        self.assertEqual(server.request("PUT", "/api/setup/jellyfin/personal-account", '{"userId":"aaaa1111"}',
                                        SETUP).status, 200)
        saved = fixture.store.load()
        self.assertEqual(saved.personal_account, PersonalAccount(user_id="aaaa1111", name="admin"))
        self.assertEqual((saved.url, saved.api_key), (original.url, original.api_key))
        environment = {"PRIMETIME_CONFIG_DIR": fixture.root}
        configuration = ServerConfiguration(environment=environment, load_saved_credentials=True)
        self.assertEqual(configuration.jellyfin.personal_user_id, "aaaa1111")
        self.assertEqual(server.request("PUT", "/api/setup/jellyfin/personal-account", '{"userId":null}',
                                        SETUP).status, 200)
        cleared = ServerConfiguration(environment=environment, load_saved_credentials=True)
        self.assertIsNone(cleared.jellyfin.personal_user_id)
        self.assertEqual(fixture.jellyfin.paths("POST"), [])

    def test_personal_account_changes_refuse_a_changed_connection(self):
        fixture = SetupFixture(self, saved=CONNECTED)
        fixture.store.save(SavedCredentials(url="http://other:8096", api_key="old-key"))
        response = fixture.server().request("PUT", "/api/setup/jellyfin/personal-account", '{"userId":null}', SETUP)
        self.assertEqual(response.status, 409)
        self.assertIn("Jellyfin settings changed while you were working.", response.text)
        fixture.services.credentials = None
        response = fixture.server().request("PUT", "/api/setup/jellyfin/personal-account", '{"userId":null}', SETUP)
        self.assertEqual((response.status, response.json()["error"]["message"]),
                         (503, "PrimeTime can't save Jellyfin settings here."))
        self.assertEqual(fixture.reloads.count, 0)


class ReloadSignalTests(unittest.TestCase):
    def test_reload_signal_wakes_the_waiter_once_fired_even_before_it_waits(self):
        early = ReloadSignal()
        early.fire()
        self.assertTrue(early.wait(timeout=5))  # returns immediately: the signal was buffered
        self.assertFalse(early.wait(timeout=0.01))  # and was consumed

        late = ReloadSignal()
        woken: list[bool] = []
        waiter = threading.Thread(target=lambda: woken.append(late.wait(timeout=5)))
        waiter.start()
        time.sleep(0.02)
        late.fire()
        waiter.join()
        self.assertEqual(woken, [True])

        cancelled = ReloadSignal()
        gave_up: list[bool] = []
        waiter = threading.Thread(target=lambda: gave_up.append(cancelled.wait()))
        waiter.start()
        cancelled.cancel()
        waiter.join(5)
        self.assertEqual(gave_up, [False])  # a waiter that is cancelled gives up


if __name__ == "__main__":
    unittest.main()
