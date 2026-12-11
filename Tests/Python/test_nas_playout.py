"""Checks the Python playout against a private copy of a real Swift-built database. Skips when the copy is missing.

The database is copied to a temporary directory and only compared: no rows, titles or paths are printed, and failure
messages carry counts, never values."""
from __future__ import annotations

import os
import shutil
import unittest

from primetime.database.sqlite import Database
from primetime.programming.schedule_day import Calendar
from support import NAS_DATABASE, scratch
from support_channels import importable

_READY = os.path.exists(NAS_DATABASE) and importable("primetime.rules.rule_engine", "primetime.rules.smart_rule",
                                                     "primetime.rules.retired_rules",
                                                     "primetime.collections.collection_store")


@unittest.skipUnless(_READY, "needs the private NAS database copy and the rules/collections ports")
class NASPlayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = scratch(self)
        path = os.path.join(directory, "primetime.sqlite")
        shutil.copyfile(NAS_DATABASE, path)
        self.db = Database(path)
        self.addCleanup(self.db.close)
        # The NAS image runs with TZ=America/New_York.
        self.calendar = Calendar.named("America/New_York")

    def channel_ids(self) -> list[int]:
        return [row.int("id") for row in self.db.query("SELECT id FROM channels ORDER BY number")]  # type: ignore[misc]

    def test_fingerprints_match_the_stored_program_hash(self) -> None:
        from primetime.channels.channel_store import ChannelStore
        from primetime.programming.program_list import ExpansionContext
        from primetime.programming.schedule_engine import ScheduleEngine

        context = ExpansionContext(self.db)
        channels = self.channel_ids()
        self.assertTrue(channels, "the copy has no channels")
        mismatched = 0
        for channel in channels:
            draft = ChannelStore(self.db).draft(channel)
            self.assertIsNotNone(draft)
            engine = ScheduleEngine.load(channel, draft, self.db, self.calendar, context=context)
            stored = self.db.query("SELECT program_hash FROM channels WHERE id = ?", channel)[0].string("program_hash")
            if engine.fingerprint != stored:
                mismatched += 1
        self.assertEqual(mismatched, 0, f"{mismatched} of {len(channels)} channel fingerprints differ")

    def test_every_cursor_round_trips_byte_for_byte(self) -> None:
        from primetime.programming.schedule_engine import State

        rows = self.db.query("SELECT cursor FROM airings WHERE cursor IS NOT NULL")
        self.assertTrue(rows, "the copy has no cursors")
        undecodable = changed = 0
        for row in rows:
            text = row.string("cursor")
            state = State.decode_cursor(text)
            if state is None:
                undecodable += 1
            elif state.encoded() != text:
                changed += 1
        self.assertEqual((undecodable, changed), (0, 0),
                         f"{undecodable} undecodable and {changed} re-encoded differently of {len(rows)} cursors")

    def test_extending_from_a_stored_airing_reproduces_the_stored_schedule(self) -> None:
        from primetime.channels.channel_store import ChannelStore
        from primetime.programming.playout_service import PlayoutService
        from primetime.programming.schedule_engine import ScheduleEngine

        differing = 0
        for channel in self.channel_ids():
            stored = [PlayoutService.draft(row) for row in self.db.query(
                "SELECT * FROM airings WHERE channel_id = ? ORDER BY start", channel)]
            if len(stored) < 4:
                continue
            draft = ChannelStore(self.db).draft(channel)
            engine = ScheduleEngine.load(channel, draft, self.db, self.calendar)
            resume = stored[len(stored) // 2]
            expected = stored[len(stored) // 2 + 1:]
            built = engine.build(resume.end, stored[-1].end, resume=resume)
            if built != expected:
                differing += 1
        self.assertEqual(differing, 0, f"{differing} channels extend differently")


if __name__ == "__main__":
    unittest.main()
