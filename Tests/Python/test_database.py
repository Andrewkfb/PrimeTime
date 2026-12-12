"""Port of `DatabaseTests.swift` plus the Python migration policy (schema 12 only)."""
from __future__ import annotations

import os
import shutil
import sqlite3
import threading
import unittest

from primetime.configuration import ConfigurationError
from primetime.database.migrations import (MIGRATIONS, NEWER_SCHEMA_MESSAGE, OLDER_SCHEMA_MESSAGE,
                                           UNVERSIONED_DATA_MESSAGE)
from primetime.database.sqlite import Database, Row, SQLiteError
from support import NAS_DATABASE, scratch, test_database


def database_at_version(version: int, path: str = ":memory:") -> Database:
    """A database migrated only to `version`, the way the Swift server would have left it."""
    db = Database(path)
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    for index, sql in enumerate(MIGRATIONS[:version]):
        db.execute(sql)
        db.run("INSERT INTO schema_migrations (version, applied_at) VALUES (?, 'then')", index + 1)
    return db


class DatabaseTests(unittest.TestCase):
    def test_migrations_apply_once_and_record_versions(self):
        path = os.path.join(scratch(self), "primetime.sqlite")
        db = Database(path)
        db.migrate()
        self.assertEqual(db.schema_version, len(MIGRATIONS))
        self.assertEqual(db.query("PRAGMA journal_mode")[0].string("journal_mode"), "wal")
        # Every migration ran in order, and the retired-rule capture marker was cleared as Swift's capture does.
        versions = [row.int("version") for row in db.query("SELECT version FROM schema_migrations ORDER BY version")]
        self.assertEqual(versions, list(range(1, 13)))
        self.assertTrue(all(row.string("applied_at").endswith("Z") for row in db.query("SELECT applied_at FROM schema_migrations")))
        self.assertEqual(db.query("SELECT * FROM settings"), [])
        db.close()
        # Reopening and migrating again changes nothing.
        reopened = Database(path)
        reopened.migrate()
        self.assertEqual(reopened.query("SELECT COUNT(*) AS n FROM schema_migrations")[0].int("n"), len(MIGRATIONS))
        # SWIFT-PARITY (policy): Swift would apply a newly appended migration; this server refuses anything it
        # did not create itself.
        with self.assertRaises(ConfigurationError) as caught:
            reopened.migrate(MIGRATIONS + ["CREATE TABLE extra (id INTEGER PRIMARY KEY)"])
        self.assertEqual(str(caught.exception), OLDER_SCHEMA_MESSAGE)
        reopened.close()

    def test_binding_rows_and_transactions(self):
        db = Database(":memory:")
        db.execute("CREATE TABLE t (i INTEGER, r REAL, s TEXT, b INTEGER, n TEXT)")
        db.run("INSERT INTO t VALUES (?, ?, ?, ?, ?)", 42, 1.5, "it's", True, None)
        row = db.query("SELECT * FROM t")[0]
        self.assertEqual(row.int("i"), 42)
        self.assertEqual(row.double("r"), 1.5)
        self.assertEqual(row.string("s"), "it's")
        self.assertEqual(row.bool("b"), True)
        self.assertIsNone(row["n"])

        def failing():
            db.run("INSERT INTO t (i) VALUES (1)")
            db.run("INSERT INTO missing_table VALUES (1)")
        with self.assertRaises(SQLiteError):
            db.transaction(failing)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM t")[0].int("n"), 1)
        self.assertEqual(db.run("UPDATE t SET i = 7"), 1)

    def test_json_functions_are_available(self):
        db = Database(":memory:")
        rows = db.query("SELECT value FROM json_each(?)", '["Drama","Comedy"]')
        self.assertEqual([row.string("value") for row in rows], ["Drama", "Comedy"])

    def test_concurrent_insert_returns_its_own_row_id(self):
        db = test_database()
        db.execute("CREATE TABLE insert_probe (id INTEGER PRIMARY KEY, name TEXT)")
        failures = []

        def work(n: int) -> None:
            name = f"row-{n}"
            row_id = db.insert("INSERT INTO insert_probe (name) VALUES (?)", name)
            if db.query("SELECT name FROM insert_probe WHERE id = ?", row_id)[0].string("name") != name:
                failures.append(n)
        threads = [threading.Thread(target=work, args=(n,)) for n in range(100)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM insert_probe")[0].int("n"), 100)

    def test_row_accessors_follow_swift(self):
        db = Database(":memory:")
        row = db.query("SELECT 7 AS i, -2.9 AS r, '12' AS s, NULL AS n, x'00' AS blob, 0 AS f")[0]
        self.assertEqual((row.int("i"), row.int64("i"), row.double("i"), row.string("i")), (7, 7, 7.0, None))
        self.assertEqual((row.int("r"), row.double("r"), row.bool("r")), (-2, -2.9, True))
        self.assertEqual((row.string("s"), row.int("s"), row.double("s")), ("12", None, None))
        self.assertEqual((row.int("n"), row.string("n"), row.bool("n")), (None, None, None))
        self.assertIsNone(row["blob"])  # BLOBs read as NULL, as in Swift
        self.assertEqual(row.bool("f"), False)
        self.assertIsNone(row.int("missing"))
        merged = row.merging({"s": "x", "extra": 1})
        self.assertEqual((merged.string("s"), merged.int("extra"), row.string("s")), ("x", 1, "12"))
        self.assertEqual(Row({"a": 1}), Row({"a": 1}))

    def test_cached_rule_index_is_cleared_on_writes(self):
        db = Database(":memory:")
        db.execute("CREATE TABLE t (i INTEGER)")
        db.cached_rule_index = "index"
        db.query("SELECT * FROM t")
        self.assertEqual(db.cached_rule_index, "index")
        db.run("UPDATE t SET i = 1")  # no rows changed
        self.assertEqual(db.cached_rule_index, "index")
        db.run("INSERT INTO t VALUES (1)")
        self.assertIsNone(db.cached_rule_index)
        db.cached_rule_index = "index"
        db.execute("SELECT 1")  # execute always clears, like Swift
        self.assertIsNone(db.cached_rule_index)

    def test_insert_lock_snapshot_and_errors(self):
        root = scratch(self)
        db = Database(os.path.join(root, "a.sqlite"))
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
        self.assertEqual(db.insert("INSERT INTO t (name) VALUES (?)", "a"), 1)
        self.assertEqual(db.with_lock(lambda: db.insert("INSERT INTO t (name) VALUES (?)", "b")), 2)
        with db.locked():
            self.assertEqual(db.last_insert_row_id, 2)
        db.snapshot(os.path.join(root, "copy.sqlite"))
        copy = sqlite3.connect(os.path.join(root, "copy.sqlite"))
        self.assertEqual(copy.execute("SELECT name FROM t ORDER BY id").fetchall(), [("a",), ("b",)])
        copy.close()
        with self.assertRaises(SQLiteError) as caught:
            db.query("SELECT * FROM nowhere")
        self.assertTrue(str(caught.exception).startswith("SQLite error 1: no such table"))
        with self.assertRaises(SQLiteError):
            Database(os.path.join(root, "missing", "x.sqlite"))
        # A nested transaction fails like Swift's, and the outer one is rolled back.
        with self.assertRaises(SQLiteError):
            db.transaction(lambda: db.transaction(lambda: None))
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM t")[0].int("n"), 2)
        db.close()

    def test_foreign_keys_are_enforced(self):
        db = test_database()
        with self.assertRaises(SQLiteError):
            db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id) VALUES (99, 0, 'movie', 1)")


class MigrationPolicyTests(unittest.TestCase):
    def test_older_schemas_are_refused(self):
        for version in range(1, len(MIGRATIONS)):
            db = database_at_version(version)
            with self.assertRaises(ConfigurationError) as caught:
                db.migrate()
            self.assertEqual(str(caught.exception), OLDER_SCHEMA_MESSAGE, version)
            self.assertEqual(db.schema_version, version)

    def test_newer_schemas_are_refused(self):
        db = test_database()
        db.run("INSERT INTO schema_migrations (version, applied_at) VALUES (13, 'later')")
        with self.assertRaises(ConfigurationError) as caught:
            db.migrate()
        self.assertEqual(str(caught.exception), NEWER_SCHEMA_MESSAGE)

    def test_unversioned_data_is_refused(self):
        db = Database(":memory:")
        db.execute(MIGRATIONS[0])
        db.run("INSERT INTO libraries (provider_id, name) VALUES ('x', 'Movies')")
        with self.assertRaises(ConfigurationError) as caught:
            db.migrate()
        self.assertEqual(str(caught.exception), UNVERSIONED_DATA_MESSAGE)

    def test_a_pending_capture_is_finished_only_when_nothing_needs_it(self):
        db = test_database()
        db.run("INSERT INTO settings (key, value) VALUES ('retiredRuleCapture', 'pending')")
        db.migrate()
        self.assertEqual(db.query("SELECT * FROM settings"), [])
        db.run("INSERT INTO settings (key, value) VALUES ('retiredRuleCapture', 'pending')")
        db.run("INSERT INTO collections (title, created_at, updated_at) VALUES ('Saved', 'now', 'now')")
        with self.assertRaises(ConfigurationError):
            db.migrate()
        self.assertEqual(len(db.query("SELECT * FROM settings")), 1)

    def test_a_schema_created_by_python_matches_the_migrations(self):
        db = test_database()
        tables = {row.string("name") for row in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({"items", "channels", "airings", "collections", "retired_rule_results",
                         "collection_publications"} <= tables)
        self.assertNotIn("youtube_quota", tables)
        self.assertEqual(db.query("PRAGMA foreign_key_check"), [])


@unittest.skipUnless(os.path.exists(NAS_DATABASE), "the private NAS database copy is not available")
class NASDatabaseTests(unittest.TestCase):
    def test_the_nas_database_opens_without_changes(self):
        root = scratch(self)
        path = os.path.join(root, "primetime.sqlite")
        shutil.copyfile(NAS_DATABASE, path)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(NAS_DATABASE + suffix):
                shutil.copyfile(NAS_DATABASE + suffix, path + suffix)
        db = Database(path)
        self.assertEqual(db.schema_version, 12)
        before = db.query("SELECT COUNT(*) AS n, MAX(applied_at) AS last FROM schema_migrations")[0].as_dict()
        db.migrate()
        self.assertEqual(db.query("SELECT COUNT(*) AS n, MAX(applied_at) AS last FROM schema_migrations")[0].as_dict(),
                         before)
        self.assertEqual(db.query("PRAGMA integrity_check")[0].string("integrity_check"), "ok")
        db.close()


if __name__ == "__main__":
    unittest.main()
