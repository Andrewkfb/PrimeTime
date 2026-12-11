"""Port of the credential store, configuration precedence and backup cases in `SetupTests.swift`."""
from __future__ import annotations

import json
import os
import stat
import unittest

from primetime.configuration import ConfigurationError, JellyfinSource, ServerConfiguration
from primetime.database.sqlite import Database
from primetime.operations.backup import Backups
from primetime.providers.credential_store import CredentialStore, PersonalAccount, SavedCredentials
from primetime import swiftjson
from support import scratch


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
        # TODO(wave 3): PersonalDataCache.prepare(for: saved.jellyfin) leaves the cache `.ready`.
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


if __name__ == "__main__":
    unittest.main()
