"""Port of `PickerTests.swift`."""
from __future__ import annotations

import unittest

from primetime.app import AppServices
from primetime.programming.playout_service import PlayoutService
from support import RunningServer, test_database
from support_channels import channel_router


class PickerTests(unittest.TestCase):
    def test_picker_search_paginates_stable_matches_and_preserves_search_filters(self) -> None:
        db = test_database()

        def fill() -> None:
            for n in range(1, 66):
                db.run("""
                    INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
                    VALUES (?, ?, 'movie', 'Holiday 100% Film', 'shared title', 'now', 600000000)
                    """, n, f"movie-{n}")
            db.run("""
                INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, missing) VALUES
                (66, 'wrong-title', 'movie', 'Holiday 1000 Film', 'shared title', 'now', 0),
                (67, 'missing', 'movie', 'Holiday 100% Film', 'shared title', 'now', 1),
                (68, 'show', 'series', 'A Holiday Series', 'shared title', 'now', 0)
                """)
            db.run("""
                INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, series_id, runtime_ticks)
                VALUES (69, 'episode', 'episode', 'Pilot', 'pilot', 'now', 68, 600000000)
                """)
            db.run("INSERT INTO collections (id, title, created_at, updated_at) VALUES (4, 'Test collection', 'now', 'now')")
            db.run("INSERT INTO provider_collections (id, provider_id, title, sort_title) "
                   "VALUES (4, 'collection', 'Test collection', 'test collection')")
            db.run("INSERT INTO libraries (id, provider_id, name, locations) VALUES (1, 'videos', 'Videos', '[]')")
            db.run("INSERT INTO video_groups (id, name, path, library_id) VALUES (1, 'Holiday Folder', '/holiday', 1)")
            db.run("""
                INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, video_group_id, runtime_ticks)
                VALUES (70, 'video', 'video', 'Holiday Video', 'holiday video', 'now', 1, 600000000)
                """)

        db.transaction(fill)
        server = RunningServer(self, channel_router(AppServices(db=db, playout=PlayoutService(db))))
        base = "/api/library/search"
        for query, total, offset, ids in [
            ("kind=movie&q=100%25", 65, 0, list(range(1, 61))),
            ("kind=movie&q=100%25&offset=60", 65, 60, list(range(61, 66))),
            ("kind=movie&q=100%25&offset=120", 65, 120, []),
            ("kind=episode&q=A", 0, 0, []),
            ("kind=episode&q=Holiday", 1, 0, [69]),
            ("kind=videoSources&q=H", 1, 0, [1]),
            ("kind=videoSources&q=Holiday", 2, 0, [1, 70]),
        ]:
            with self.subTest(query=query):
                response = server.request("GET", f"{base}?{query}")
                self.assertEqual(response.status, 200)
                page = response.json()
                self.assertEqual((page["total"], page["offset"]), (total, offset))
                self.assertEqual([result["refID"] for result in page["results"]], ids)
        for pagination, kinds in [("", ["pcollection", "collection"]), ("&limit=1", ["pcollection"]),
                                  ("&limit=1&offset=1", ["collection"])]:
            response = server.request("GET", f"{base}?kind=collections{pagination}")
            self.assertEqual(response.status, 200)
            page = response.json()
            self.assertEqual(page["total"], 2)
            self.assertEqual([result["kind"] for result in page["results"]], kinds)
        self.assertEqual(server.request("GET", f"{base}?kind=nope").status, 400)
        self.assertEqual(server.request("GET", base).status, 400)


if __name__ == "__main__":
    unittest.main()
