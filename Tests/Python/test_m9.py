"""Port of the library parts of `M9Tests.swift`.

`nestedMigrationPreservesReferencesAndSubtreeScheduling` starts from a schema-7 database, which the Python server
refuses by design; its hierarchy rebuild and Flagged-tab assertions run here on a schema-12 database. The mirror
cases are in `test_jellyfin_client.py`; `publicationsAreOptIn...` belongs to the collections area.
"""
from __future__ import annotations

import unittest

from primetime.library.library_queries import LibraryQueries, LibraryTab
from primetime.sync.video_hierarchy import VideoHierarchy
from support import test_database


class NestedVideoGroupTests(unittest.TestCase):
    def setUp(self):
        db = self.db = test_database()
        db.run("INSERT INTO libraries (id, provider_id, name, kind, locations) "
               "VALUES (1, 'videos', 'Videos', 'homevideos', '[\"/videos\"]')")
        db.run("INSERT INTO video_groups (id, library_id, name, path, numbered_course, favorite, root_id) "
               "VALUES (42, 1, 'Course', '/videos/Course', 1, 1, 42)")
        for item_id, name in [(1, "2 Intro.mp4"), (2, "Part_A/10 End.mp4"), (3, "Part_A/3 More.mp4"),
                              (4, "PartXA/4 Other.mp4")]:
            db.run("""
                INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, relative_path, group_order, runtime_ticks, problems, synced_at)
                VALUES (?, ?, 'video', 1, ?, ?, ?, 42, ?, ?, 600000000, '', 'fixture')
                """, item_id, f"v{item_id}", name, name, "/videos/Course/" + name, name, item_id)
        db.run("INSERT INTO video_groups (id, library_id, name, path, root_id) VALUES (43, 1, 'Loose Videos', '/videos', 43)")
        db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, "
               "relative_path, group_order, runtime_ticks, synced_at) VALUES (5, 'v5', 'video', 1, 'Loose', 'loose', "
               "'/videos/Loose.mp4', 43, 'Loose.mp4', 0, 600000000, 'fixture')")

    def test_hierarchy_rebuild_keeps_identities_and_never_absorbs_siblings(self):
        db = self.db
        db.transaction(lambda: VideoHierarchy.rebuild(db))
        sub = db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'")[0].int("id")
        members = lambda group: sorted(row.int("item_id") for row in db.query(  # noqa: E731
            "SELECT item_id FROM video_group_members WHERE group_id = ?", group))
        self.assertEqual(members(sub), [2, 3])
        self.assertEqual(members(42), [1, 2, 3, 4])
        self.assertEqual(members(43), [5])
        original = db.query("SELECT * FROM video_groups WHERE id = 42")[0]
        self.assertTrue(original.bool("numbered_course") and original.bool("favorite"))
        db.transaction(lambda: VideoHierarchy.rebuild(db))
        self.assertEqual(db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'")[0].int("id"), sub)
        self.assertEqual(db.query("PRAGMA foreign_key_check"), [])
        # A subtree whose videos all went missing retires; scoped rebuilds leave other roots alone.
        db.run("UPDATE items SET missing = 1 WHERE id IN (2, 3)")
        db.transaction(lambda: VideoHierarchy.rebuild(db, roots={42}))
        self.assertEqual(db.query("SELECT missing FROM video_groups WHERE id = ?", sub)[0].bool("missing"), True)
        self.assertEqual(db.query("SELECT missing FROM video_groups WHERE id = 43")[0].bool("missing"), False)
        VideoHierarchy.rebuild(db, roots=set())  # an empty scope is a no-op

    def test_flagged_entries_list_channels_using_the_video_through_its_subfolder(self):
        db = self.db
        db.transaction(lambda: VideoHierarchy.rebuild(db))
        sub = db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'")[0].int("id")
        for channel_id, number, name, group in [(1, 9, "Course", 42), (2, 10, "Part", sub)]:
            db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (?, ?, ?, 'now', 'now')",
                   channel_id, number, name)
            db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id) VALUES (?, 0, 'videoGroup', ?)",
                   channel_id, group)
        db.run("UPDATE items SET problems = 'container' WHERE id = 2")
        flagged = LibraryQueries(db).page(tab=LibraryTab.flagged, search=None, genre=None, sort=None, offset=0, limit=20)
        self.assertEqual(flagged.entries[0].usedBy, ["9 Course", "10 Part"])
        group = LibraryQueries(db).video_group(42)
        self.assertEqual([folder.title for folder in group.folders], ["PartXA", "Part_A"])  # SQL binary order
        self.assertEqual(group.subfolders, ["Part_A", "PartXA"])
        self.assertEqual([video.title for video in group.videos][:2], ["2 Intro.mp4", "Part_A/10 End.mp4"])
        self.assertEqual(LibraryQueries(db).video_group(sub).parentID, 42)
        self.assertIsNone(LibraryQueries(db).video_group(999))


if __name__ == "__main__":
    unittest.main()
