"""Port of `LineupTests.swift`."""
from __future__ import annotations

import json
import time
import unittest

from primetime.app import AppServices
from primetime.channels.channel_store import ChannelDraft, ChannelStore
from primetime.programming.playout_service import PlayoutService
from primetime.programming.program_list import ChannelEntry, EntryKind
from support import RunningServer, test_database
from support_channels import channel_router


def serve(case: unittest.TestCase, db) -> RunningServer:  # noqa: ANN001
    return RunningServer(case, channel_router(AppServices(db=db, playout=PlayoutService(db))))


class LineupTests(unittest.TestCase):
    def test_lineup_exposes_current_airing_and_schedule_health_alongside_unchanged_channel_list(self) -> None:
        db = test_database()
        store = ChannelStore(db)
        now = int(time.time())
        group = store.create_group("Movies")
        db.run("""
            INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, missing) VALUES
            (1, 'movie-1', 'movie', 'Winter Film', 'winter film', 'now', 0),
            (2, 'movie-2', 'movie', 'Missing Film', 'missing film', 'now', 1)
            """)
        movies = store.create(ChannelDraft(name="Movies", number=105, favorite=True, groupIDs=[group.id], entries=[
            ChannelEntry(kind=EntryKind.movie, refID=1), ChannelEntry(kind=EntryKind.movie, refID=2),
            ChannelEntry(kind=EntryKind.collection, refID=77)]), "now")
        empty = store.create(ChannelDraft(name="Empty", number=106), "now")
        off_air = store.create(ChannelDraft(name="Off Air", number=107,
                                            entries=[ChannelEntry(kind=EntryKind.movie, refID=1)]), "now")
        db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (?, ?, ?, 1, 0)",
               movies, now - 60, now + 600)
        db.run("INSERT INTO airings (channel_id, start, end, seq_index, airing_kind) VALUES (?, ?, ?, 0, 'offAir')",
               off_air, now - 60, now + 600)
        server = serve(self, db)
        response = server.request("GET", "/api/channels/lineup")
        self.assertEqual(response.status, 200)
        rows = response.json()["channels"]
        self.assertEqual([row["channel"]["id"] for row in rows], [movies, empty, off_air])
        self.assertEqual(rows[0]["channel"]["groupIDs"], [group.id])
        self.assertTrue(rows[0]["channel"]["favorite"])
        self.assertEqual(rows[0]["currentTitle"], "Winter Film")
        self.assertEqual(rows[0]["channel"]["entryCount"], 3)
        self.assertEqual(rows[0]["missingEntries"], 2)
        self.assertTrue(rows[0]["hasScheduledMedia"])
        self.assertTrue(590 <= rows[0]["horizonSeconds"] <= 600)
        self.assertIsNone(rows[1].get("currentTitle"))
        self.assertEqual(rows[1]["horizonSeconds"], 0)
        self.assertEqual(rows[2]["currentTitle"], "Off air")
        self.assertFalse(rows[2]["hasScheduledMedia"])
        self.assertNotIn("streamURL", response.text)
        response = server.request("GET", "/api/channels")
        self.assertEqual([channel["id"] for channel in response.json()["channels"]], [movies, empty, off_air])
        self.assertNotIn("currentTitle", response.text)

    def test_next_lineup_number_is_only_an_estimate_and_full_lineup_reports_exhaustion(self) -> None:
        db = test_database()
        store = ChannelStore(db)
        store.create(ChannelDraft(name="Last number", number=999), "now")
        server = serve(self, db)
        self.assertEqual(server.request("GET", "/api/channels/next-number").json()["number"], 1)
        store.create(ChannelDraft(name="Another client", number=1), "now")
        response = server.request("POST", "/api/channels", '{"name":"Draft number","number":null}')
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["channel"]["number"], 2)
        db.run("""
            WITH RECURSIVE numbers(n) AS (VALUES(3) UNION ALL SELECT n + 1 FROM numbers WHERE n < 998)
            INSERT INTO channels (name, number, order_mode, created_at, updated_at)
            SELECT 'Fixture', n, 'custom', 'now', 'now' FROM numbers
            """)
        self.assertIsNone(server.request("GET", "/api/channels/next-number").json().get("number"))
        response = server.request("POST", "/api/channels", '{"name":"No free number"}')
        self.assertEqual(response.status, 400)
        self.assertIn("All channel numbers from 1 to 999 are in use", response.text)

    def test_renumber_confirmation_requires_the_previewed_moves_even_after_concurrent_lineup_changes(self) -> None:
        db = test_database()
        store = ChannelStore(db)
        first = store.create(ChannelDraft(name="First", number=101), "now")
        server = serve(self, db)
        uri = "/api/channels/renumber"
        plan = server.request("POST", uri, '{"start":201,"step":1}').json()
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["changes"][0]["to"], 201)
        second = store.create(ChannelDraft(name="Second", number=102), "now")
        plan = server.request("POST", uri, json.dumps({"start": 201, "step": 1, "apply": True, "expected": [
            {"channelID": first, "from": 101, "to": 201}]})).json()
        self.assertFalse(plan["applied"])
        self.assertEqual([change["channelID"] for change in plan["changes"]], [first, second])
        self.assertEqual([s.number for s in store.summaries()], [101, 102])
        plan = server.request("POST", uri, json.dumps({"start": 201, "step": 1, "apply": True, "expected": [
            {"channelID": first, "from": 101, "to": 201}, {"channelID": second, "from": 102, "to": 202}]})).json()
        self.assertTrue(plan["applied"])
        self.assertEqual([s.number for s in store.summaries()], [201, 202])
        self.assertEqual(server.request("POST", uri, '{"start":0,"step":1}').status, 400)


if __name__ == "__main__":
    unittest.main()
