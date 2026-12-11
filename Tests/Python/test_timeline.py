"""Port of `TimelineTests.swift`."""
from __future__ import annotations

import unittest

from primetime.channels.channel_routes import PreviewRequest
from primetime.channels.channel_store import ChannelDraft, ChannelStore, ChannelValidationError
from primetime.core.channels import OrderMode
from primetime.programming.channel_programming import ChannelProgramming, DayTemplate, ProgramSlot
from primetime.programming.playout_service import PlayoutService
from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramCandidate
from primetime.programming.schedule_day import Calendar
from primetime.programming.schedule_engine import ScheduleEngine
from support import RunningServer
from support_channels import channel_router, item_id, playout_fixture


class TimelineTests(unittest.TestCase):
    def test_slot_provenance_does_not_change_playout_and_includes_filler_and_cuts(self) -> None:
        calendar = Calendar.named("UTC")
        start = calendar.date_from(2026, 11, 17)
        slot = ProgramSlot(id="slot", startMinute=60, amount=ProgramSlot.Amount.duration, minutes=15, trim=True,
                           filler=ProgramSlot.Filler.none)
        programming = ChannelProgramming(mode=ChannelProgramming.Mode.programmed,
                                         templates=[DayTemplate(id="day", slots=[slot])])
        item = ProgramCandidate(item_id=1, duration=1800, show_key="one", season=None, episode=None, release="2000")
        engine = ScheduleEngine(channel_id=1, config=programming, simple_order=OrderMode.custom, programs=[item],
                                sources={"day/slot": [item]}, folders={}, calendar=calendar)
        rows = engine.build(start, start + 86400, None)
        self.assertEqual([row.airing_kind for row in rows], ["offAir", "program", "offAir"])
        self.assertIsNone(rows[0].source_slot_id)
        self.assertIsNone(rows[2].source_slot_id)
        self.assertEqual((rows[1].source_slot_id, rows[1].source_template_id), ("slot", "day"))
        self.assertEqual((rows[1].start, rows[1].end, rows[1].out_point), (start + 3600, start + 4500, 900))
        self.assertTrue(all(a.end == b.start for a, b in zip(rows, rows[1:])))
        # Provenance never enters the persisted scheduling cursor.
        self.assertTrue(all("sourceSlotID" not in (row.cursor or "") for row in rows))

    def test_uses_local_day_across_dst_and_includes_more_than_thirty_blocks(self) -> None:
        db, _provider, _services, _clock = playout_fixture(self)
        calendar = Calendar.named("America/New_York")
        clock = calendar.date_from(2026, 10, 30, 12)
        playout = PlayoutService(db, calendar=calendar, now=lambda: clock)
        movie = item_id(db, "m1")
        # Tiny fixtures exercise the day preview cap; real files are never requested.
        db.run("UPDATE items SET runtime_ticks = ? WHERE id = ?", 60 * 10_000_000, movie)
        request = PreviewRequest(orderMode=OrderMode.custom, entries=[ChannelEntry(kind=EntryKind.movie, refID=movie)],
                                 date="2026-11-01")
        result = playout.timeline(request)
        self.assertEqual((result.dayEnd - result.dayStart).total_seconds(), 25 * 3600)
        self.assertEqual(len(result.blocks), 1500)
        self.assertFalse(result.truncated or result.historical)
        self.assertEqual((result.coveredFrom, result.coveredThrough), (result.dayStart, result.dayEnd))
        self.assertTrue(all(block.slotID is None and not block.preserved for block in result.blocks))
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM airings")[0].int("n"), 0)
        spring_clock = calendar.date_from(2026, 3, 1)
        spring = PlayoutService(db, calendar=calendar, now=lambda: spring_clock)
        request.date = "2026-03-08"
        spring_day = spring.timeline(request)
        self.assertEqual((spring_day.dayEnd - spring_day.dayStart).total_seconds(), 23 * 3600)
        self.assertEqual(len(spring_day.blocks), 1380)

    def test_marks_truncation_and_preserves_current_airing_and_rejects_invalid_dates(self) -> None:
        db, _provider, services, _clock = playout_fixture(self)
        movie = item_id(db, "m1")
        channel = ChannelStore(db).create(ChannelDraft(name="Timeline", entries=[
            ChannelEntry(kind=EntryKind.movie, refID=movie)]), "test")
        services.playout.rebuild(channel_id=channel)
        before = db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", channel)
        request = PreviewRequest(id=channel, orderMode=OrderMode.custom,
                                 entries=[ChannelEntry(kind=EntryKind.movie, refID=movie)])
        current = services.playout.timeline(request)
        self.assertTrue(current.blocks[0].preserved)
        self.assertGreater(current.coveredFrom, current.dayStart)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM airings WHERE channel_id = ?", channel)[0].int("n"),
                         len(before))
        db.run("UPDATE items SET runtime_ticks = ? WHERE id = ?", 10 * 10_000_000, movie)
        dense = PreviewRequest(orderMode=OrderMode.custom, entries=request.entries, date="2027-01-16")
        result = services.playout.timeline(dense)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.blocks), 2000)
        self.assertLess(result.coveredThrough, result.dayEnd)
        for date in ("2026-02-30", "2035-01-01"):
            bad = PreviewRequest(id=channel, orderMode=OrderMode.custom, entries=request.entries, date=date)
            with self.assertRaises(ChannelValidationError):
                services.playout.timeline(bad)

    def test_route_returns_only_admin_forecast_fields_and_validates_input(self) -> None:
        db, _provider, services, _clock = playout_fixture(self)
        movie = item_id(db, "m1")
        time_zone = services.playout.calendar.identifier
        server = RunningServer(self, channel_router(services))
        response = server.request("POST", "/api/channels/timeline",
                                  f'{{"orderMode":"custom","entries":[{{"kind":"movie","refID":{movie}}}]}}')
        self.assertEqual(response.status, 200)
        result = response.json()
        self.assertTrue(result["blocks"])
        self.assertEqual((result["blocks"][0]["itemID"], result["blocks"][0]["mediaKind"]), (movie, "movie"))
        self.assertEqual(result["timeZone"], time_zone)
        for word in ("streamURL", "cursor", "token"):
            self.assertNotIn(word, response.text)
        response = server.request("GET", "/api/guide?includeTimeZone=1")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["timeZone"], time_zone)
        response = server.request("POST", "/api/channels/timeline", '{"orderMode":"custom","entries":[],"date":"bad"}')
        self.assertEqual(response.status, 400)


if __name__ == "__main__":
    unittest.main()
