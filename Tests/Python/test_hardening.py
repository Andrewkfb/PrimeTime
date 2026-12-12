"""Port of the backup, restore, config lock and operation log cases in `HardeningTests.swift`."""
from __future__ import annotations

import json
import os
import unittest

from primetime import swiftjson
from primetime.app import AppServices, make_router
from primetime.configuration import ConfigurationError, JellyfinConfiguration
from primetime.providers.jellyfin_client import JellyfinClient
from primetime.database.migrations import MIGRATIONS, OLDER_SCHEMA_MESSAGE
from primetime.database.sqlite import Database
from primetime.operations.backup import BackupArchive, BackupFile, Backups, ConfigLock, checksum
from primetime.operations.operations import Event, OperationLog, Outcome
from support import RunningServer, scratch
from test_database import database_at_version

PNG = bytes([137, 80, 78, 71])


def populated_database(path: str) -> Database:
    """A schema-12 database with the kinds of state a backup must carry (Swift's `playoutFixture` stand-in)."""
    db = Database(path)
    db.migrate()
    db.run("INSERT INTO libraries (id, provider_id, name) VALUES (1, 'lib', 'Movies')")
    db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, synced_at) "
           "VALUES (1, 'm1', 'movie', 1, 'Heat', 'Heat', 'now')")
    db.run("INSERT INTO video_groups (id, library_id, name, path, root_id) VALUES (1, 1, 'Course', '/c', 1)")
    db.run("INSERT INTO video_groups (id, library_id, name, path, parent_id, root_id, numbered_course, favorite) "
           "VALUES (2, 1, 'Extras', '/c/extras', 1, 1, 1, 1)")
    db.run("INSERT INTO channels (id, number, name, logo_file, programming, created_at, updated_at) "
           "VALUES (1, 1, 'Backup', 'test.png', ?, 'now', 'now')", '{"mode":"programmed","templates":[]}')
    db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id) VALUES (1, 0, 'movie', 1)")
    db.run("INSERT INTO channel_groups (id, name) VALUES (1, 'Movies')")
    db.run("INSERT INTO channel_group_members VALUES (1, 1)")
    db.run("INSERT INTO collections (id, title, rule, image_file, created_at, updated_at) "
           "VALUES (1, 'Smart', 'MOVIE', 'test.png', 'now', 'now')")
    db.run("INSERT INTO collection_publications (collection_id, marker, enabled, server_id, remote_id) "
           "VALUES (1, 'backup-owned', 1, 'fixture-server', 'fixture-mirror')")
    db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (1, 100, 200, 1, 0)")
    db.run("INSERT INTO settings VALUES ('test', 'saved')")
    return db


def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def read(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


class BackupTests(unittest.TestCase):
    def test_backup_round_trip_preserves_programming_and_artwork(self):
        root = scratch(self)
        db = populated_database(os.path.join(root, "primetime.sqlite"))
        for folder in ("logos", "images"):
            write(os.path.join(root, folder, "test.png"), PNG)
        write(os.path.join(root, "server.env"), b"secret")
        backup = Backups.export(db, root)
        decoded = swiftjson.decode(BackupArchive, swiftjson.loads(backup))
        self.assertEqual(len(decoded.files), 3)
        self.assertEqual([file.path for file in decoded.files], ["primetime.sqlite", "images/test.png", "logos/test.png"])
        self.assertNotIn(b"secret", backup)
        target = os.path.join(root, "restored")
        write(os.path.join(target, "primetime.sqlite"), b"previous")
        previous = Backups.restore(backup, target)
        self.assertEqual(read(os.path.join(previous, "primetime.sqlite")), b"previous")
        self.assertTrue(os.path.basename(previous).startswith("restore-previous-"))
        restored = Database(os.path.join(target, "primetime.sqlite"))
        self.assertEqual(restored.schema_version, len(MIGRATIONS))
        self.assertEqual(restored.query("PRAGMA foreign_key_check"), [])
        self.assertEqual(restored.query("SELECT rule FROM collections WHERE id = 1")[0].string("rule"), "MOVIE")
        self.assertEqual(restored.query("SELECT programming FROM channels")[0].string("programming"),
                         '{"mode":"programmed","templates":[]}')
        self.assertEqual(restored.query("SELECT value FROM settings WHERE key = 'test'")[0].string("value"), "saved")
        self.assertEqual(restored.query("SELECT COUNT(*) AS n FROM channel_group_members")[0].int("n"), 1)
        self.assertEqual(restored.query("SELECT marker FROM collection_publications")[0].string("marker"), "backup-owned")
        nested = restored.query("SELECT * FROM video_groups WHERE id = 2")[0]
        self.assertTrue(nested.int("parent_id") is not None and nested.int("root_id") is not None)
        self.assertTrue(nested.bool("numbered_course") and nested.bool("favorite"))
        self.assertEqual(restored.query("SELECT item_id FROM airings")[0].int("item_id"), 1)
        self.assertEqual(read(os.path.join(target, "images/test.png")), PNG)
        self.assertFalse(any(name.startswith(".restore-") for name in os.listdir(target)))

    def test_backup_round_trip_replays_the_playout(self):
        """The playout half of `backupRoundTripPreservesProgrammingAndArtwork`: a restored database reconnected to the
        same library keeps every channel's guide, including programmed channels and saved collections."""
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.channels.guide_queries import GuideQueries
        from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionStore
        from primetime.programming.channel_programming import (ChannelProgramming, DatedOverride, DayTemplate,
                                                               ProgramSlot)
        from primetime.programming.playout_service import PlayoutService
        from primetime.programming.program_list import ChannelEntry, EntryKind
        from primetime.rules.smart_rule import SmartRule
        from primetime.util import iso_now
        from support_channels import item_id, new_york, playout_fixture
        root = scratch(self)
        db, provider, services, clock = playout_fixture(self)
        movie = item_id(db, "m1")
        channel = ChannelStore(db).create(ChannelDraft(name="Backup", entries=[ChannelEntry(EntryKind.movie, movie)]),
                                          iso_now())
        collection = CollectionDraft(title="Smart", rule=SmartRule(expr="MOVIE"),
                                     entries=[CollectionEntry(EntryKind.movie, movie)])
        collection_id = CollectionStore(db).create(collection, iso_now())
        slot = ProgramSlot(id="saved-slot", startMinute=0, entry=ChannelEntry(EntryKind.primeCollection, collection_id))
        programming = ChannelProgramming(mode=ChannelProgramming.Mode.programmed,
                                         templates=[DayTemplate(id="saved-day", slots=[slot])],
                                         overrides=[DatedOverride(date="2027-01-16", template=DayTemplate(
                                             id="copied", name="Backup special", slots=[slot]))])
        programmed = ChannelStore(db).create(ChannelDraft(name="Programmed", entries=[
            ChannelEntry(EntryKind.rule, 0, rule=SmartRule(expr="MOVIE")),
            ChannelEntry(EntryKind.primeCollection, collection_id)], programming=programming), iso_now())
        services.playout.refresh_all()
        start = int(clock())
        original = GuideQueries(db).airings([channel], start, start + 86400)
        backup = Backups.export(db, root)
        target = os.path.join(root, "restored")
        os.makedirs(target)
        Backups.restore(backup, target)
        restored = Database(os.path.join(target, "primetime.sqlite"))
        self.assertEqual(ChannelStore(restored).draft(programmed).programming, programming)
        self.assertEqual(CollectionStore(restored).draft(collection_id).rule, collection.rule)
        playout = PlayoutService(restored, calendar=new_york(), now=clock)
        reconnect = AppServices(db=restored, provider=provider, playout=playout)
        reconnect.sync.run_full("test")
        self.assertIsNotNone(reconnect.sync.status.lastSuccessAt, reconnect.sync.status.error)
        guide = GuideQueries(restored).airings([channel], start, start + 86400)
        self.assertTrue(original[channel])
        self.assertEqual([airing.itemID for airing in guide[channel]], [airing.itemID for airing in original[channel]])
        self.assertTrue(GuideQueries(restored).airings([programmed], start, start + 86400).get(programmed))

    def test_archive_format_matches_swift(self):
        root = scratch(self)
        db = Database(":memory:")
        db.migrate()
        backup = Backups.export(db, root)
        archive = json.loads(backup)
        self.assertEqual(list(archive), ["createdAt", "files", "formatVersion", "schemaVersion"])
        self.assertEqual(list(archive["files"][0]), ["bytes", "crc32", "data", "path"])
        self.assertEqual((archive["formatVersion"], archive["schemaVersion"]), (1, 12))
        self.assertIn(b"\\/", backup)  # base64 slashes are escaped like JSONEncoder does
        file = archive["files"][0]
        self.assertEqual(file["crc32"], checksum(swiftjson.decode(bytes, file["data"])))
        self.assertTrue(backup.startswith(b'{"createdAt":"'))

    def test_backup_rejects_corruption_paths_newer_schemas_and_running_server(self):
        root = scratch(self)
        db = Database(":memory:")
        db.migrate()
        data = Backups.export(db, root)

        def archive() -> BackupArchive:
            return swiftjson.decode(BackupArchive, swiftjson.loads(data))
        corrupt = archive()
        corrupt.files[0].crc32 = "bad"
        with self.assertRaises(ConfigurationError):
            Backups.restore(swiftjson.encode_bytes(corrupt), root)
        escape = archive()
        escape.files.append(BackupFile.of("../escape", b""))
        with self.assertRaises(ConfigurationError):
            Backups.restore(swiftjson.encode_bytes(escape), root)
        newer = archive()
        newer.schemaVersion += 1
        with self.assertRaises(ConfigurationError) as caught:
            Backups.restore(swiftjson.encode_bytes(newer), root)
        self.assertEqual(str(caught.exception), "Unsupported backup format/schema or duplicate files.")
        unversioned = json.loads(data)
        del unversioned["formatVersion"]
        with self.assertRaises(swiftjson.DecodeError):
            Backups.restore(json.dumps(unversioned).encode(), root)
        duplicate = archive()
        duplicate.files.append(duplicate.files[0])
        with self.assertRaises(ConfigurationError):
            Backups.restore(swiftjson.encode_bytes(duplicate), root)
        lock = ConfigLock(root)
        with self.assertRaises(ConfigurationError) as caught:
            ConfigLock(root)
        self.assertEqual(str(caught.exception),
                         "PrimeTime is running against this config directory. Stop it before restoring.")
        lock.release()
        ConfigLock(root).release()
        self.assertTrue(os.path.exists(os.path.join(root, ".server.lock")))
        self.assertEqual(checksum(b"123456789"), "cbf43926")
        self.assertEqual(os.listdir(root), [".server.lock"])

    def test_restoring_an_older_schema_needs_the_swift_server(self):
        root = scratch(self)
        old = database_at_version(11, os.path.join(root, "old.sqlite"))
        data = Backups.export(old, root)
        self.assertEqual(json.loads(data)["schemaVersion"], 11)
        target = os.path.join(root, "target")
        os.mkdir(target)
        with self.assertRaises(ConfigurationError) as caught:
            Backups.restore(data, target)
        self.assertEqual(str(caught.exception), OLDER_SCHEMA_MESSAGE)
        self.assertEqual(os.listdir(target), [])

    def test_export_refuses_unsafe_artwork(self):
        root = scratch(self)
        db = populated_database(os.path.join(root, "primetime.sqlite"))
        write(os.path.join(root, "logos", "test.png"), PNG)
        with self.assertRaises(OSError):
            Backups.export(db, root)  # images/test.png is missing
        outside = os.path.join(root, "outside")
        write(os.path.join(outside, "test.png"), PNG)
        os.symlink(outside, os.path.join(root, "images"))
        with self.assertRaises(ConfigurationError) as caught:
            Backups.export(db, root)
        self.assertEqual(str(caught.exception), "Artwork directories must not be symbolic links.")
        os.remove(os.path.join(root, "images"))
        os.makedirs(os.path.join(root, "images"))
        os.symlink(os.path.join(outside, "test.png"), os.path.join(root, "images", "test.png"))
        with self.assertRaises(ConfigurationError):
            Backups.export(db, root)
        db.run("UPDATE collections SET image_file = '../x'")
        with self.assertRaises(ConfigurationError) as caught:
            Backups.export(db, root)
        self.assertEqual(str(caught.exception), "Invalid artwork path.")

    def test_valid_paths(self):
        for path in ["primetime.sqlite", "logos/a-b_c.png", "images/X1.jpg"]:
            self.assertTrue(Backups.valid_path(path), path)
        for path in ["logos/", "logos/..", "logos/.", "logos/a/b", "other/a", "logos/é.png", "logos/a b",
                     "primetime.sqlite-wal", "/logos/a"]:
            self.assertFalse(Backups.valid_path(path), path)

    def test_interrupted_restore_recovers_moved_and_not_yet_moved_files(self):
        root = scratch(self)
        previous = os.path.join(root, "restore-previous-test")
        write(os.path.join(previous, "primetime.sqlite"), b"old")
        write(os.path.join(root, "primetime.sqlite"), b"new")
        write(os.path.join(root, "logos/test"), b"untouched")
        write(os.path.join(root, "images/new"), b"restored")
        write(os.path.join(root, ".restore-in-progress.json"),
              b'{"previous":"restore-previous-test","existed":["primetime.sqlite","logos"]}')
        Backups.recover_interrupted_restore(root)
        self.assertEqual(read(os.path.join(root, "primetime.sqlite")), b"old")
        self.assertEqual(read(os.path.join(root, "logos/test")), b"untouched")
        self.assertFalse(os.path.exists(os.path.join(root, "images")))  # did not exist before the restore
        self.assertFalse(os.path.exists(os.path.join(root, ".restore-in-progress.json")))
        write(os.path.join(root, ".restore-in-progress.json"), b'{"previous":"../elsewhere","existed":[]}')
        with self.assertRaises(ConfigurationError):
            Backups.recover_interrupted_restore(root)


class OperationLogTests(unittest.TestCase):
    def test_operation_logs_rotate_within_budget(self):
        root = scratch(self)
        log = OperationLog(root, max_bytes=100, generations=2)
        for _ in range(30):
            log.record(Event.sync, Outcome.succeeded)
        self.assertEqual(sorted(os.listdir(os.path.join(root, "logs"))),
                         ["operations.1.jsonl", "operations.2.jsonl", "operations.jsonl"])
        self.assertTrue(log.is_writable)

    def test_lines_match_swift(self):
        root = scratch(self)
        log = OperationLog(root)
        log.record(Event.startup, Outcome.started)
        log.record(Event.batch, Outcome.failed, id=999)
        lines = read(os.path.join(root, "logs", "operations.jsonl")).decode().splitlines()
        self.assertRegex(lines[0], r'^\{"time":"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ","event":"startup","outcome":"started"\}$')
        self.assertTrue(lines[1].endswith('"event":"batch","outcome":"failed","id":999}'))

    def test_operation_logs_are_readable_newest_first_across_generations(self):
        root = scratch(self)
        db = Database(":memory:")
        db.migrate()
        log = OperationLog(root, max_bytes=200, generations=2)
        log.record(Event.startup, Outcome.started)
        for _ in range(5):
            log.record(Event.sync, Outcome.succeeded)
        log.record(Event.nightly, Outcome.succeeded)
        log.record(Event.batch, Outcome.failed, id=999)
        recent = log.recent(100)
        self.assertEqual((recent[0].event, recent[1].event), ("batch", "nightly"))
        self.assertEqual(len(log.recent(3)), 3)
        server = RunningServer(self, make_router(AppServices(db=db, config_directory=root, log=log)))
        page = server.request("GET", "/api/system/logs?limit=2")
        self.assertEqual(page.status, 200)
        body = page.json()
        self.assertTrue(body["available"])
        self.assertEqual(len(body["entries"]), 2)
        self.assertEqual(body["entries"][0], {"time": recent[0].time, "event": "batch", "outcome": "failed", "id": 999})
        self.assertEqual(body["entries"][1]["event"], "nightly")
        download = server.request("GET", "/api/system/logs/download")
        self.assertEqual(download.status, 200)
        self.assertIn("primetime-operations.jsonl", download.header("Content-Disposition"))
        self.assertEqual((download.header("Content-Type"), download.header("Cache-Control")),
                         ("application/x-ndjson", "no-store"))
        lines = download.text.split("\n")
        lines = [line for line in lines if line]
        self.assertEqual(len(lines), len(recent))
        self.assertIn("batch", lines[-1])
        unlogged = RunningServer(self, make_router(AppServices(db=db, config_directory=root)))
        self.assertEqual(unlogged.request("GET", "/api/system/logs").json(), {"available": False, "entries": []})
        self.assertEqual(unlogged.request("GET", "/api/system/logs/download").body, b"")

    def test_log_subjects_for_entries_from_earlier_releases(self):
        root = scratch(self)
        db = Database(":memory:")
        db.migrate()
        db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (5, 5, 'News', 'now', 'now')")
        os.makedirs(os.path.join(root, "logs"))
        write(os.path.join(root, "logs", "operations.jsonl"),
              b'{"time":"t1","event":"live","outcome":"started","id":5}\nnot json\n'
              b'{"time":"t2","event":"playback","outcome":"started","id":9}\n')
        server = RunningServer(self, make_router(AppServices(db=db, config_directory=root, log=OperationLog(root))))
        for limit, expected in [("0", 1), ("5000", 2), ("x", 2)]:
            self.assertEqual(len(server.request("GET", f"/api/system/logs?limit={limit}").json()["entries"]), expected)
        entries = server.request("GET", "/api/system/logs").json()["entries"]
        self.assertEqual(entries[1], {"time": "t1", "event": "live", "outcome": "started", "id": 5, "subject": "News"})
        self.assertNotIn("subject", entries[0])

    def test_an_unwritable_log_reports_it(self):
        root = scratch(self)
        write(os.path.join(root, "logs"), b"a file where the folder should be")
        log = OperationLog(root)
        log.record(Event.sync, Outcome.started)
        self.assertFalse(log.is_writable)


class FakeJellyfin(JellyfinClient):
    def __init__(self, version=None, error=False):
        super().__init__(JellyfinConfiguration("http://nas", "k"), transport=lambda _: None)
        self.version = version
        self.error = error

    def server_version(self):
        if self.error:
            raise ConnectionError("secret-host refused")
        return self.version


class ArtworkRouteTests(unittest.TestCase):
    def test_artwork_mutations_remove_only_unreferenced_files_and_backups_keep_their_copy(self):
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.collections.collection_store import CollectionDraft, CollectionStore
        from primetime.operations.artwork import Artwork
        from primetime.util import iso_now
        from support import test_database
        root = scratch(self)
        db = test_database()
        channel = db.transaction(lambda: ChannelStore(db).create(ChannelDraft(name="Artwork"), iso_now()))
        collection = db.transaction(lambda: CollectionStore(db).create(CollectionDraft(title="Artwork"), iso_now()))
        server = RunningServer(self, make_router(AppServices(db=db, config_directory=root)))
        for route, folder, table, column, owner in [
                (f"channels/{channel}/logo", "logos", "channels", "logo_file", channel),
                (f"collections/{collection}/image", "images", "collections", "image_file", collection)]:
            def current() -> str:
                return db.query(f"SELECT {column} AS file FROM {table} WHERE id = ?", owner)[0].string("file")

            previous = None
            for _ in range(2):
                response = server.request("PUT", f"/api/{route}", PNG, {"Content-Type": "image/png"})
                self.assertEqual(response.status, 200)
                if previous is not None:
                    self.assertFalse(os.path.exists(os.path.join(root, folder, previous)))
                previous = current()
            archive = swiftjson.decode(BackupArchive, swiftjson.loads(Backups.export(db, root)))
            self.assertEqual(server.request("DELETE", f"/api/{route}").status, 200)
            self.assertFalse(os.path.exists(os.path.join(root, folder, previous)))
            self.assertTrue(any(file.path == f"{folder}/{previous}" and file.data == PNG for file in archive.files))
            self.assertEqual(server.request("PUT", f"/api/{route}", PNG, {"Content-Type": "image/png"}).status, 200)
            file = current()
            self.assertIn(server.request("DELETE", f"/api/{table}/{owner}").status, (200, 204))
            self.assertFalse(os.path.exists(os.path.join(root, folder, file)))
        write(os.path.join(root, "keep.png"), b"\x01")
        Artwork.remove("../keep.png", "logos", root, db)
        self.assertTrue(os.path.exists(os.path.join(root, "keep.png")))


class SystemRouteTests(unittest.TestCase):
    def test_operational_routes_export_state_and_show_low_horizons(self):
        root = scratch(self)
        db = Database(":memory:")
        db.migrate()
        db.run("INSERT INTO channels (number, name, created_at, updated_at) VALUES (1, 'No schedule', 'now', 'now')")
        services = AppServices(db=db, config_directory=root, log=OperationLog(root))
        server = RunningServer(self, make_router(services))
        status = server.request("GET", "/api/system/status")
        self.assertEqual(status.status, 200)
        body = status.json()
        self.assertEqual(body["channels"][0]["warning"], True)
        self.assertFalse(body["jellyfinConfigured"])
        self.assertEqual(body, {"channels": [{"id": 1, "name": "No schedule", "seconds": 0, "warning": True}],
                                "jellyfinConfigured": False, "logging": "ok"})
        backup = server.request("GET", "/api/system/backup")
        self.assertEqual(backup.status, 200)
        self.assertEqual(backup.header("Cache-Control"), "no-store")
        self.assertEqual(backup.header("Content-Type"), "application/json")
        self.assertEqual(backup.header("Content-Disposition"), 'attachment; filename="primetime-backup.json"')
        self.assertEqual(swiftjson.decode(BackupArchive, backup.json()).schemaVersion, len(MIGRATIONS))

    def test_status_reports_syncs_nightly_runs_and_the_jellyfin_version(self):
        db = Database(":memory:")
        db.migrate()
        db.run("INSERT INTO sync_runs (trigger, started_at, finished_at, status) VALUES ('startup', 'a', 'b', 'succeeded')")
        db.run("INSERT INTO sync_runs (trigger, started_at, status) VALUES ('webhook', 'c', 'running')")
        db.run("INSERT INTO settings VALUES ('lastNightly', 'n')")
        db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (2, 2, 'Far', 'now', 'now')")
        db.run("INSERT INTO libraries (id, provider_id, name) VALUES (1, 'l', 'L')")
        db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) VALUES (1, 'i', 'movie', 'T', 'T', 'now')")
        db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (2, 0, 4102444800, 1, 0)")
        body = RunningServer(self, make_router(AppServices(db=db, provider=FakeJellyfin("10.11.0")))).request(
            "GET", "/api/system/status").json()
        self.assertEqual(body["fullSync"], {"startedAt": "a", "finishedAt": "b", "status": "succeeded"})
        self.assertEqual(body["webhookSync"], {"startedAt": "c", "status": "running"})
        self.assertEqual((body["nightly"], body["jellyfinConfigured"], body["jellyfinVersion"], body["logging"]),
                         ("n", True, "10.11.0", "unavailable"))
        self.assertFalse(body["channels"][0]["warning"])
        failing = RunningServer(self, make_router(AppServices(db=db, provider=FakeJellyfin(error=True)))).request(
            "GET", "/api/system/status").json()
        self.assertTrue(failing["jellyfinConfigured"])
        self.assertNotIn("jellyfinVersion", failing)
        other = RunningServer(self, make_router(AppServices(db=db, provider=object()))).request(
            "GET", "/api/system/status").json()
        self.assertFalse(other["jellyfinConfigured"])


if __name__ == "__main__":
    unittest.main()
