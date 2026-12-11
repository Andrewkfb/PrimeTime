"""Port of `ScheduleTests.swift`. `m6MigrationPreservesExistingAiringsAndAllowsOffAir` starts from a schema-4
database, which the Python server refuses by design, so it is not ported."""
from __future__ import annotations

import copy
import unittest
from datetime import datetime, timezone

from primetime import swiftjson
from primetime.channels.channel_routes import PreviewRequest
from primetime.channels.channel_store import ChannelDraft, ChannelStore, ChannelValidationError
from primetime.channels.guide_queries import GuideQueries
from primetime.core.channels import Airing, OrderMode
from primetime.programming.channel_programming import ChannelProgramming, DatedOverride, DayTemplate, \
    FillerSettings, ProgramSlot
from primetime.programming.playout_builder import AiringDraft
from primetime.programming.playout_service import PlayoutService
from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramCandidate, ProgramList
from primetime.programming.schedule_day import Calendar
from primetime.programming.schedule_engine import ScheduleEngine
from primetime.util import iso_now
from support import RunningServer, test_database
from support_channels import channel_router, item_id, playout_fixture

UTC = Calendar.gmt()
NY = Calendar.named("America/New_York")
MONDAY = 1_792_368_000  # 2026-10-19 00:00 UTC
Amount, Order = ProgramSlot.Amount, ProgramSlot.Order


def candidate(item: int, duration: int = 300, show: str | None = None, episode: int | None = None,
              part: str | None = None, part_number: int | None = None) -> ProgramCandidate:
    return ProgramCandidate(item_id=item, duration=duration, show_key=show or f"item:{item}", season=1,
                            episode=episode if episode is not None else item, release=f"{item:04d}", part_key=part,
                            part_number=part_number)


def slot(id: str = "slot", amount: ProgramSlot.Amount = Amount.one, minute: int | None = 0) -> ProgramSlot:  # noqa: A002
    return ProgramSlot(id=id, amount=amount, startMinute=minute)


def engine(slots: list[ProgramSlot], programs: list[ProgramCandidate], config: ChannelProgramming | None = None,
           folders: dict | None = None, fallback: ProgramCandidate | None = None,
           calendar: Calendar = UTC) -> ScheduleEngine:
    p = copy.deepcopy(config) if config is not None else ChannelProgramming()
    p.mode = ChannelProgramming.Mode.programmed
    if not p.templates:
        p.templates = [DayTemplate(id="daily", slots=slots)]
    sources: dict[str, list[ProgramCandidate]] = {}
    for template in p.all_templates:
        for item in template.slots:
            sources.setdefault(template.id + "/" + item.id, programs)
    return ScheduleEngine(channel_id=1, config=p, simple_order=OrderMode.custom, programs=programs, sources=sources,
                          folders=folders or {}, fallback=fallback, calendar=calendar)


def programs(airings: list[AiringDraft]) -> list[AiringDraft]:
    return [airing for airing in airings if airing.airing_kind == "program"]


def at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


class ScheduleEngineTests(unittest.TestCase):
    def test_programmed_defaults_validation_and_yearly_ranges(self) -> None:
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed)
        p.validate([], OrderMode.random)
        self.assertEqual(len(p.templates), 1)
        self.assertEqual(p.templates[0].name, "Every day")
        self.assertEqual((p.templates[0].slots[0].startMinute, p.templates[0].slots[0].order), (0, Order.shuffle))
        for simple, expected in [(OrderMode.show, Order.show), (OrderMode.season, Order.season),
                                 (OrderMode.miniMarathon, Order.miniMarathon)]:
            seeded = ChannelProgramming(mode=ChannelProgramming.Mode.programmed)
            seeded.validate([], simple)
            self.assertEqual(seeded.templates[0].slots[0].order, expected)
        yearly = DayTemplate(match=DayTemplate.Match.yearly, dateStart="12-20", dateEnd="01-05")
        self.assertTrue(yearly.matches(UTC.date_from(2027, 1, 3), UTC))
        self.assertFalse(yearly.matches(UTC.date_from(2027, 2, 3), UTC))
        self.assertFalse(ChannelProgramming.valid_month_day("02-30"))
        self.assertFalse(ChannelProgramming.valid_month_day("2-01"))
        p.templates[0].slots[0].count = 51
        with self.assertRaises(ChannelValidationError):
            p.validate([], OrderMode.custom)
        p.templates[0].slots[0].count = 1
        p.templates[0].slots[0].guide = ProgramSlot.Guide.block
        with self.assertRaises(ChannelValidationError):
            p.validate([], OrderMode.custom)

    def test_simple_filler_and_multipart_stay_together_and_resume(self) -> None:
        p = ChannelProgramming()
        p.filler.folder = "/ads"
        p.filler.order = FillerSettings.Order.ordered
        items = [candidate(1, part="two", part_number=1), candidate(2, part="two", part_number=2), candidate(3)]
        e = engine([], items, config=p, folders={"/ads": [candidate(9, 30)]})
        e.config.mode = ChannelProgramming.Mode.simple
        first = e.build(MONDAY, MONDAY + 1, None)
        self.assertEqual([a.item_id for a in first], [1, 2, 9])
        second = e.build(first[-1].end, first[-1].end + 1, first[-1])
        self.assertEqual([a.item_id for a in second], [3, 9])
        self.assertTrue(first[0].cursor == first[1].cursor == first[2].cursor)
        random = copy.deepcopy(e)
        random.config.randomStart = True
        random.programs = [candidate(n) for n in range(1, 101)]
        self.assertEqual(random.build(MONDAY, MONDAY + 1, None), random.build(MONDAY, MONDAY + 1, None))

    def test_day_template_priority_chosen_days_and_no_match(self) -> None:
        start = UTC.date_from(2026, 10, 19)
        weekend = DayTemplate(id="weekend", name="Weekend", match=DayTemplate.Match.weekends, slots=[slot("weekend")])
        weekday = DayTemplate(id="weekday", name="Weekday", match=DayTemplate.Match.weekdays, slots=[slot("weekday")])
        p = ChannelProgramming(templates=[weekend, weekday, DayTemplate(id="all", slots=[slot("all")])])
        e = engine([], [candidate(1)], config=p)
        e.sources["weekday/weekday"] = [candidate(2)]
        self.assertEqual(programs(e.build(start, start + 1, None))[0].item_id, 2)
        weekend.match = DayTemplate.Match.chosen
        weekend.days = [2]
        p.templates = [weekend, weekday]
        e = engine([], [candidate(1)], config=p)
        e.sources["weekend/weekend"] = [candidate(3)]
        self.assertEqual(programs(e.build(start, start + 1, None))[0].item_id, 3)
        p.templates = [DayTemplate(id="none", match=DayTemplate.Match.weekends, slots=[slot()])]
        no_match = engine([], [candidate(1)], config=p).build(start, start + 1, None)
        self.assertEqual(len(no_match), 1)
        self.assertEqual((no_match[0].airing_kind, no_match[0].item_id), ("offAir", 0))

    def test_timed_slots_start_late_or_skip_and_follow_immediately(self) -> None:
        first = slot("first")
        first.entry = ChannelEntry(kind=EntryKind.movie, refID=1)
        second = slot("second", minute=60)
        second.skipIfLate = True
        e = engine([first, second], [candidate(1, 7200)])
        e.sources["daily/second"] = [candidate(2)]
        self.assertEqual([a.item_id for a in programs(e.build(MONDAY, MONDAY + 1, None))], [1])
        e.config.templates[0].slots[1].skipIfLate = False
        late = programs(e.build(MONDAY, MONDAY + 1, None))
        self.assertEqual([a.item_id for a in late], [1, 2])
        self.assertEqual(late[1].start, MONDAY + 7200)
        e.config.templates[0].slots[1].startMinute = None
        self.assertEqual(programs(e.build(MONDAY, MONDAY + 1, None))[1].start, MONDAY + 7200)

    def test_slot_amounts_and_multipart_episodes(self) -> None:
        items = [candidate(1), candidate(2), candidate(3)]
        for amount, count in [(Amount.one, 1), (Amount.count, 2), (Amount.all, 3), (Amount.duration, 3)]:
            s = slot(amount=amount)
            s.count, s.minutes = 2, 15
            self.assertEqual(len(programs(engine([s], items).build(MONDAY, MONDAY + 1, None))), count, amount)
        s = slot(amount=Amount.episodeParts)
        p = ChannelProgramming(keepPartsTogether=False)
        parts = [candidate(1, part="showdown", part_number=1), candidate(2, part="showdown", part_number=2),
                 candidate(3)]
        self.assertEqual([a.item_id for a in programs(engine([s], parts, config=p).build(MONDAY, MONDAY + 1, None))],
                         [1, 2])
        s.amount = Amount.untilNext
        flood = programs(engine([s, slot("next", minute=15)], items).build(MONDAY, MONDAY + 1, None))
        self.assertEqual([a.item_id for a in flood[:3]], [1, 2, 3])
        self.assertEqual(flood[3].start, MONDAY + 900)
        self.assertEqual(ProgramList.multipart("Showdown (Part 2)")[1], 2)
        self.assertIsNone(ProgramList.multipart("A Part of Life"))

    def test_duration_trimming_tail_modes_and_fit_attempts(self) -> None:
        s = slot(amount=Amount.duration)
        s.minutes, s.tail = 15, ProgramSlot.Tail.offAir
        result = engine([s], [candidate(1, 600)]).build(MONDAY, MONDAY + 1, None)
        self.assertEqual(len(programs(result)), 1)
        self.assertEqual((result[1].airing_kind, result[1].end), ("offAir", MONDAY + 900))
        s.trim = True
        result = engine([s], [candidate(1, 600)]).build(MONDAY, MONDAY + 1, None)
        self.assertEqual(len(programs(result)), 2)
        self.assertEqual(programs(result)[1].out_point, 300)
        s.trim, s.discardAttempts = False, 1
        result = engine([s], [candidate(1, 1200), candidate(2, 600)]).build(MONDAY, MONDAY + 1, None)
        self.assertEqual([a.item_id for a in programs(result)], [2])
        s.discardAttempts, s.tail = 0, ProgramSlot.Tail.filler
        result = engine([s], [candidate(1, 600)], fallback=candidate(9, 20)).build(MONDAY, MONDAY + 1, None)
        self.assertEqual((result[1].airing_kind, result[1].loop, result[1].out_point, result[1].end),
                         ("fallback", True, 20, MONDAY + 900))
        s.tail = ProgramSlot.Tail.next
        result = engine([s, slot("after", minute=None)], [candidate(1, 600)]).build(MONDAY, MONDAY + 1, None)
        self.assertEqual(programs(result)[1].start, MONDAY + 600)

    def test_slot_orders_are_deterministic_and_shuffle_does_not_repeat(self) -> None:
        items = [candidate(3), candidate(1), candidate(2)]
        for order in [Order.custom, Order.inOrder, Order.seasonEpisode, Order.shuffle, Order.random,
                      Order.shuffleShows]:
            s = slot(amount=Amount.count)
            s.count, s.order = 6, order
            e = engine([s], items)
            result = e.build(MONDAY, MONDAY + 1, None)
            self.assertEqual(result, e.build(MONDAY, MONDAY + 1, None))
            ids = [a.item_id for a in programs(result)]
            if order == Order.custom:
                self.assertEqual(ids[:3], [3, 1, 2])
            if order == Order.inOrder:
                self.assertEqual(ids[:3], [1, 2, 3])
            if order == Order.shuffle:
                self.assertEqual((len(set(ids[:3])), len(set(ids[-3:]))), (3, 3))
        s = slot(amount=Amount.all)
        s.order = Order.shuffleShows
        shows = [candidate(2, show="series:a", episode=2), candidate(1, show="series:a", episode=1),
                 candidate(4, show="series:b", episode=2), candidate(3, show="series:b", episode=1)]
        ids = [a.item_id for a in programs(engine([s], shows).build(MONDAY, MONDAY + 1, None))]
        self.assertIn(ids, ([1, 2, 3, 4], [3, 4, 1, 2]))

    def test_show_rotation_keeps_its_place_across_days_and_extensions(self) -> None:
        items = [candidate(1, show="series:a"), candidate(2, show="series:a"), candidate(3, show="series:b"),
                 candidate(4, show="series:b")]
        for rotation in [ProgramSlot.Rotation.ordered, ProgramSlot.Rotation.shuffled]:
            s = slot()
            s.rotation = rotation
            e = engine([s], items)
            first = e.build(MONDAY, MONDAY + 2 * 86400, None)
            following = e.build(first[-1].end, MONDAY + 4 * 86400, first[-1])
            full = e.build(MONDAY, MONDAY + 4 * 86400, None)
            self.assertEqual(first + following, full)
            ids = [a.item_id for a in programs(full)]
            self.assertEqual(set(ids[:2]), {1, 3})
            self.assertEqual(set(ids[-2:]), {2, 4})

    def test_filler_placement_padding_and_overrides(self) -> None:
        for placement in FillerSettings.Placement:
            p = ChannelProgramming()
            p.filler.folder, p.filler.order, p.filler.clips, p.filler.placement = \
                "/ads", FillerSettings.Order.ordered, 2, placement
            result = engine([slot()], [candidate(1)], config=p, folders={"/ads": [candidate(9, 30)]}).build(
                MONDAY, MONDAY + 1, None)
            self.assertEqual(len([a for a in result if a.airing_kind == "filler"]),
                             4 if placement == FillerSettings.Placement.both else 2)
            self.assertEqual(programs(result)[0].start,
                             MONDAY + (0 if placement == FillerSettings.Placement.after else 60))
        for padding, boundary in [(FillerSettings.Padding.quarterHour, 900), (FillerSettings.Padding.halfHour, 1800),
                                  (FillerSettings.Padding.hour, 3600)]:
            p = ChannelProgramming()
            p.filler.folder, p.filler.order, p.filler.padding, p.filler.clips = \
                "/ads", FillerSettings.Order.ordered, padding, 1
            result = engine([slot()], [candidate(1, 600)], config=p, folders={"/ads": [candidate(9, 127)]}).build(
                MONDAY, MONDAY + 1, None)
            self.assertEqual([a for a in result if a.airing_kind == "filler"][-1].end, MONDAY + boundary)
            self.assertTrue(any(a.out_point is not None and a.airing_kind == "filler" for a in result))
        p = ChannelProgramming()
        p.filler.folder, p.filler.amount, p.filler.minutes = "/ads", FillerSettings.Amount.minutes, 1
        s = slot()
        s.filler, s.fillerFolder = ProgramSlot.Filler.folder, "/other"
        result = engine([s], [candidate(1)], config=p, folders={"/ads": [candidate(9, 20)],
                                                                 "/other": [candidate(10, 40)]}).build(
            MONDAY, MONDAY + 1, None)
        self.assertEqual([a.item_id for a in result if a.airing_kind == "filler"], [10, 10])
        self.assertEqual(result[2].out_point, 20)
        s.filler = ProgramSlot.Filler.none
        result = engine([s], [candidate(1)], config=p, folders={"/ads": [candidate(9, 20)]}).build(
            MONDAY, MONDAY + 1, None)
        self.assertFalse(any(a.airing_kind == "filler" for a in result))

    def test_daylight_saving_templates_use_local_calendar_days(self) -> None:
        start = NY.date_from(2026, 11, 1)
        result = engine([slot(minute=360)], [candidate(1)], calendar=NY).build(start, start + 1, None)
        self.assertEqual(programs(result)[0].start, start + 7 * 3600)  # fall-back day: 6 AM is 7 elapsed hours in
        self.assertEqual(result[-1].end, start + 25 * 3600)

    def test_shuffle_cycles_continue_across_midnight_and_slot_shuffle_ignores_times(self) -> None:
        items = [candidate(n, show="series:a" if n < 6 else "series:b", episode=n) for n in range(1, 11)]
        for order in [Order.shuffle, Order.shuffleShows]:
            s = slot()
            s.order = order
            result = programs(engine([s], items).build(MONDAY, MONDAY + 10 * 86400, None))
            self.assertEqual(len({a.item_id for a in result}), 10)
            if order == Order.shuffleShows:
                self.assertEqual([a.item_id for a in result if a.item_id < 6], [1, 2, 3, 4, 5])
                self.assertEqual([a.item_id for a in result if a.item_id >= 6], [6, 7, 8, 9, 10])
        p = ChannelProgramming(shuffleSlots=True)
        a = slot("a", minute=600)
        a.skipIfLate = True
        e = engine([a, slot("b", minute=900)], [candidate(1)], config=p)
        result = programs(e.build(MONDAY, MONDAY + 1, None))
        self.assertEqual([x.start for x in result], [MONDAY, MONDAY + 300])
        self.assertEqual(e.build(MONDAY, MONDAY + 1, None), e.build(MONDAY, MONDAY + 1, None))

    def test_dated_overrides_validate_and_old_programming_still_decodes(self) -> None:
        self.assertEqual(swiftjson.decode(ChannelProgramming, swiftjson.loads(b"{}")).overrides, [])
        for good in ["2026-10-25", "2028-02-29", "2026-11-01"]:
            self.assertTrue(ChannelProgramming.valid_date(good))
        for bad in ["2026-2-01", "2026-02-29", "2026-11-31", "2026-00-01", "0000-01-01", "2026-10-25T00:00:00Z"]:
            self.assertFalse(ChannelProgramming.valid_date(bad), bad)
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed)
        p.overrides = [DatedOverride(date="2026-10-25", template=DayTemplate(id="copy", slots=[slot()]))]
        p.validate([], OrderMode.custom)
        self.assertEqual(swiftjson.decode(ChannelProgramming, swiftjson.loads(swiftjson.encode(p).encode())), p)
        p.overrides.append(copy.deepcopy(p.overrides[0]))
        with self.assertRaises(ChannelValidationError):
            p.validate([], OrderMode.custom)
        p.overrides.pop()
        p.overrides[0].template.slots[0].count = 51
        with self.assertRaises(ChannelValidationError):
            p.validate([], OrderMode.custom)
        p.overrides[0].template.slots[0].count = 1
        p.overrides[0].template.slots[0].entry = ChannelEntry(kind=EntryKind.movie, refID=999)
        with self.assertRaises(ChannelValidationError):
            p.validate([], OrderMode.custom)

    def test_dated_override_wins_once_and_recurring_cursor_continues_afterward(self) -> None:
        regular = DayTemplate(id="daily", slots=[slot()])
        duplicate = copy.deepcopy(regular)
        duplicate.match = DayTemplate.Match.weekends  # Copied recurrence conditions are ignored.
        p = ChannelProgramming(templates=[regular], overrides=[DatedOverride(date="2026-10-20", template=duplicate)])
        e = engine([], [candidate(1), candidate(2), candidate(3)], config=p)
        e.sources["@date/2026-10-20/slot"] = [candidate(99)]
        full = e.build(MONDAY, MONDAY + 3 * 86400, None)
        self.assertEqual([a.item_id for a in programs(full)], [1, 99, 2])
        first_day = e.build(MONDAY, MONDAY + 86400, None)
        resumed = e.build(first_day[-1].end, MONDAY + 3 * 86400, first_day[-1])
        self.assertEqual(first_day + resumed, full)
        cursor = ScheduleEngine.State.decode_cursor(full[-1].cursor)
        self.assertEqual(cursor.positions["daily/slot"], 2)
        self.assertEqual(cursor.positions["@date/2026-10-20/slot"], 1)
        e.config.overrides = []
        self.assertEqual([a.item_id for a in programs(e.build(MONDAY, MONDAY + 3 * 86400, None))], [1, 2, 3])

    def test_override_date_uses_server_calendar_and_expires_across_dst(self) -> None:
        s = slot(amount=Amount.untilNext)
        s.trim = True
        for month, day, hours in [(3, 8, 23), (11, 1, 25)]:
            date = NY.date_from(2026, month, day)
            tomorrow = NY.adding_days(date, 1)
            key = ChannelProgramming.date_key(date, NY)
            p = ChannelProgramming(templates=[DayTemplate(id="daily", slots=[s])])
            p.overrides = [DatedOverride(date=key, template=p.templates[0])]
            e = engine([], [candidate(1, 3600)], config=p, calendar=NY)
            e.sources[f"@date/{key}/slot"] = [candidate(99, 3600)]
            built = e.build(date, tomorrow + 1, None)
            self.assertEqual(tomorrow - date, hours * 3600)
            self.assertTrue(all(a.item_id == 99 for a in built if a.start < tomorrow))
            self.assertEqual(next(a for a in built if a.start >= tomorrow).item_id, 1)
            self.assertEqual(built[0].start, date)
            self.assertTrue(any(a.end == tomorrow for a in built))
            # At 00:30 UTC, New York is still on the previous local calendar day.
            near_utc = UTC.date_from(2026, month, day + 1, 0, 30)
            self.assertEqual(p.template(near_utc, NY).id, "@date/" + key)
            self.assertEqual(p.template(tomorrow, NY).id, "daily")

    def test_random_start_override_forecast_is_independent_of_day_chunking(self) -> None:
        p = ChannelProgramming(randomStart=True, templates=[DayTemplate(id="daily", slots=[slot()])])
        p.overrides = [DatedOverride(date="2026-10-20", template=p.templates[0])]
        e = engine([], [candidate(n) for n in range(1, 51)], config=p)
        e.sources["@date/2026-10-20/slot"] = [candidate(n) for n in range(101, 151)]
        whole = e.build(MONDAY, MONDAY + 3 * 86400, None)
        chunks: list[AiringDraft] = []
        for day in range(3):
            chunks += e.build(chunks[-1].end if chunks else MONDAY, MONDAY + (day + 1) * 86400,
                              chunks[-1] if chunks else None)
        self.assertEqual(chunks, whole)

    def test_six_am_day_plan_leaves_midnight_off_air(self) -> None:
        airings = engine([slot(amount=Amount.untilNext, minute=360)], [candidate(1)]).build(
            MONDAY, MONDAY + 7 * 3600, None)
        self.assertEqual(airings[0].airing_kind, "offAir")
        self.assertEqual((airings[0].start, airings[0].end), (MONDAY, MONDAY + 6 * 3600))


class GuideMergeTests(unittest.TestCase):
    def test_guide_blocks_and_hidden_filler_cover_the_whole_window(self) -> None:
        db = test_database()
        s = slot(amount=Amount.count)
        s.count, s.guide, s.title = 2, ProgramSlot.Guide.block, "Saturday cartoons"
        p = ChannelProgramming()
        p.filler.folder = "/ads"
        drafts = engine([s], [candidate(1)], config=p, folders={"/ads": [candidate(9, 30)]}).build(
            MONDAY, MONDAY + 1, None)
        # The pure merger accepts the same metadata emitted by the engine.
        airings = [Airing(id=i, channelID=1, start=at(d.start), end=at(d.end), itemID=d.item_id, kind="video",
                          title="Video", airingKind=d.airing_kind, guideGroup=d.guide_group, guideTitle=d.guide_title,
                          guideHidden=d.guide_hidden) for i, d in enumerate(drafts)]
        merged = GuideQueries.merge_guide(airings)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].title, "Saturday cartoons")
        self.assertEqual(merged[0].end.timestamp(), MONDAY + 660)
        self.assertEqual(db.query("PRAGMA foreign_key_check"), [])

    def test_merged_guide_expands_full_groups_within_each_channel(self) -> None:
        db = test_database()
        store = ChannelStore(db)
        first = store.create(ChannelDraft(name="First"), iso_now())
        second = store.create(ChannelDraft(name="Second"), iso_now())

        def insert(channel: int, start: int, end: int, group: str, hidden: bool) -> None:
            db.run("""
                INSERT INTO airings (channel_id, start, end, seq_index, airing_kind, guide_group, guide_title,
                  guide_hidden) VALUES (?, ?, ?, 0, ?, ?, ?, ?)
                """, channel, start, end, "filler" if hidden else "program", group, "Block", int(hidden))

        insert(first, 0, 20, "daily:slot", False)
        insert(first, 20, 40, "daily:slot", True)
        insert(first, 40, 50, "daily:slot", False)
        insert(first, 50, 60, "daily:slot", True)
        insert(first, 60, 70, "next", False)
        insert(second, 0, 100, "daily:slot", False)
        guide = GuideQueries(db).airings([first], 25, 30, merged=True)
        self.assertEqual(len(guide), 1)
        self.assertEqual(len(guide[first]), 1)
        block = guide[first][0]
        self.assertEqual(block.title, "Block")
        self.assertEqual((block.start.timestamp(), block.end.timestamp()), (0, 60))

    def test_guide_window_inside_hidden_slot_keeps_preceding_program(self) -> None:
        db = test_database()
        db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (1, 101, 'Test', 'now', 'now')")
        db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) "
               "VALUES (1, 'one', 'movie', 'Main program', 'main', 'now')")
        for start, end, hidden, group in [(0, 300, False, "main"), (300, 400, True, "main"), (400, 500, True, "hidden"),
                                          (500, 600, True, "hidden-2"), (600, 900, False, "next")]:
            db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index, guide_group, guide_hidden) "
                   "VALUES (1, ?, ?, 1, 0, ?, ?)", start, end, group, int(hidden))
        query = GuideQueries(db)
        merged = query.airings([1], 450, 460, merged=True)[1]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].title, "Main program")
        self.assertEqual((merged[0].start.timestamp(), merged[0].end.timestamp()), (0, 600))
        raw = query.airings([1], 450, 460)[1]
        self.assertEqual(len(raw), 1)
        self.assertEqual(raw[0].start.timestamp(), 400)


class ScheduleServiceTests(unittest.TestCase):
    def test_slot_season_and_nested_folder_sources_resolve_from_the_cache(self) -> None:
        db, _provider, _services, _clock = playout_fixture(self)
        entry = ChannelEntry(kind=EntryKind.series, refID=item_id(db, "s1"))
        s = slot()
        s.entry, s.season = entry, 1
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, templates=[DayTemplate(id="daily", slots=[s])])
        p.filler.folder = "/media/Videos/Course"
        e = ScheduleEngine.load(1, ChannelDraft(name="Season", entries=[entry], programming=p), db, UTC)
        self.assertTrue(e.sources["daily/slot"])
        self.assertTrue(all(c.season == 1 for c in e.sources["daily/slot"]))
        self.assertEqual({c.item_id for c in e.folders.get("/media/Videos/Course", [])},
                         {item_id(db, provider_id) for provider_id in ("v1", "v2", "v10")})
        invalid = copy.deepcopy(p)
        invalid.templates[0].slots[0].entry = ChannelEntry(kind=EntryKind.movie, refID=999)
        with self.assertRaises(ChannelValidationError):
            invalid.validate([entry], OrderMode.custom)

    def test_programmed_routes_persist_preview_and_keep_current_program(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        heat = item_id(db, "m1")
        s = slot(amount=Amount.count, minute=None)
        s.count = 2
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, templates=[DayTemplate(id="daily", slots=[s])])
        body = ChannelDraft(name="Programmed", entries=[ChannelEntry(kind=EntryKind.movie, refID=heat)], programming=p)
        server = RunningServer(self, channel_router(services))
        response = server.request("POST", "/api/channels", swiftjson.encode(body))
        self.assertEqual(response.status, 200)
        detail = response.json()
        channel = detail["channel"]["id"]
        self.assertEqual(detail["programming"]["templates"][0]["slots"][0]["count"], 2)
        before = db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? ORDER BY start LIMIT 1", channel,
                          int(clock()))[0]
        services.playout.rebuild(channel_id=channel)
        self.assertEqual(len(db.query("SELECT id FROM airings WHERE id = ?", before.int("id"))), 1)
        preview = PreviewRequest(orderMode=OrderMode.custom, entries=body.entries, programming=body.programming,
                                 date="2026-10-24")
        response = server.request("POST", "/api/channels/preview", swiftjson.encode(preview))
        self.assertEqual(response.status, 200)
        self.assertEqual(len([a for a in response.json()["airings"] if a["airingKind"] == "program"]), 2)
        response = server.request("GET", "/api/library/filler-folders")
        self.assertEqual(response.status, 200)
        self.assertIn("/media/Videos/Course/Extras", response.json()["folders"])
        response = server.request("GET", "/api/library/filler-clips?q=Ten")
        self.assertEqual(response.status, 200)
        clips = response.json()["clips"]
        self.assertEqual(len(clips), 1)
        self.assertIn("Ten", clips[0]["title"])
        self.assertEqual(server.request("GET", "/api/guide?raw=1").status, 200)

    def test_edits_preserve_the_current_program_and_its_whole_filler_break(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        store = ChannelStore(db)
        p = ChannelProgramming()
        p.filler.folder, p.filler.clips = "/media/Videos/Course", 2
        channel = store.create(ChannelDraft(name="Break", entries=[ChannelEntry(kind=EntryKind.movie,
                                                                                refID=item_id(db, "m1"))],
                                            programming=p), iso_now())
        services.playout.rebuild(channel_id=channel)
        future = db.query("SELECT * FROM airings WHERE channel_id = ? AND start > ? AND airing_kind = 'program' "
                          "ORDER BY start LIMIT 1", channel, int(clock()))[0]
        clock.advance(future.int("start") + 1 - clock())
        group = db.query("SELECT * FROM airings WHERE channel_id = ? AND guide_group = ? ORDER BY start", channel,
                         future.string("guide_group"))
        self.assertEqual(len(group), 3)
        self.assertEqual(group[1].string("airing_kind"), "filler")
        p.filler.clips = 1
        db.run("UPDATE channels SET programming = ? WHERE id = ?", swiftjson.encode(p), channel)
        services.playout.rebuild(channel_id=channel)
        preserved = db.query("SELECT * FROM airings WHERE channel_id = ? AND guide_group = ? ORDER BY start", channel,
                             future.string("guide_group"))
        self.assertEqual([row.int("id") for row in preserved], [row.int("id") for row in group])
        following = db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? ORDER BY start LIMIT 3",
                             channel, group[-1].int("end"))
        self.assertEqual([row.string("airing_kind") for row in following], ["program", "filler", "program"])

    def test_cosmetic_channel_saves_preserve_random_start_playout(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        store = ChannelStore(db)
        group = store.create_group("Favorite movies")
        programming = ChannelProgramming(randomStart=True)
        programming.filler.folder, programming.filler.clips = "/media/Videos/Course", 2
        movie, episode, video = item_id(db, "m1"), item_id(db, "e1"), item_id(db, "vr")
        draft = ChannelDraft(name="Film night", number=101, entries=[
            ChannelEntry(kind=EntryKind.movie, refID=movie), ChannelEntry(kind=EntryKind.episode, refID=episode),
            ChannelEntry(kind=EntryKind.video, refID=video)], programming=programming)
        channel = store.create(draft, "test")
        services.playout.rebuild(channel_id=channel)
        before = db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", channel)
        current = next(row for row in before
                       if row.string("airing_kind") == "program" and (row.int("start") or 0) > int(clock()))
        current_start = current.int("start")
        clock.advance(current_start + 1 - clock())
        committed = [row for row in before if row.string("guide_group") == current.string("guide_group")]
        self.assertEqual([row.string("airing_kind") for row in committed], ["program", "filler", "filler"])
        next_start = committed[-1].int("end")

        server = RunningServer(self, channel_router(services))
        edited = copy.deepcopy(draft)
        edited.name, edited.number, edited.logoURL = "Weekend films", 201, "https://example.com/logo.png"
        edited.favorite, edited.groupIDs = True, [group.id]
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}", swiftjson.encode(edited)).status, 200)
        self.assertEqual(store.draft(channel), edited)
        after = db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", channel)
        self.assertEqual([row.int("id") for row in after], [row.int("id") for row in before])
        self.assertEqual([PlayoutService.draft(row) for row in after], [PlayoutService.draft(row) for row in before])

        edited.entries = [ChannelEntry(kind=EntryKind.movie, refID=movie)]
        edited.programming.filler.clips = 1
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}", swiftjson.encode(edited)).status, 200)
        kept = db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? AND start < ? ORDER BY start",
                        channel, current_start, next_start)
        self.assertEqual([row.int("id") for row in kept], [row.int("id") for row in committed])
        self.assertEqual([PlayoutService.draft(row) for row in kept], [PlayoutService.draft(row) for row in committed])
        rebuilt = db.query("SELECT * FROM airings WHERE channel_id = ? AND start >= ? ORDER BY start LIMIT 3",
                           channel, next_start)
        self.assertEqual([row.string("airing_kind") for row in rebuilt], ["program", "filler", "program"])
        self.assertEqual((rebuilt[0].int("start"), rebuilt[0].int("item_id")), (next_start, movie))

    def test_dated_override_sources_resolve_and_rebuild_preserves_current_airing(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        movie, series = item_id(db, "m1"), item_id(db, "s1")
        calendar = services.playout.calendar
        entries = [ChannelEntry(kind=EntryKind.movie, refID=movie), ChannelEntry(kind=EntryKind.series, refID=series)]
        s = slot(amount=Amount.untilNext)
        s.trim, s.entry = True, entries[0]
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, templates=[DayTemplate(id="daily", slots=[s])])
        store = ChannelStore(db)
        channel = store.create(ChannelDraft(name="Special day", entries=entries, programming=p), iso_now())
        services.playout.rebuild(channel_id=channel)
        now = int(clock())
        current = db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ?", channel, now,
                           now)[0]
        key = ChannelProgramming.date_key(clock(), calendar)
        special = copy.deepcopy(s)
        special.entry, special.filler, special.fillerFolder = entries[1], ProgramSlot.Filler.folder, \
            "/media/Videos/Course"
        p.overrides = [DatedOverride(date=key, template=DayTemplate(id="same-id", name="Special", slots=[special]))]
        draft = ChannelDraft(name="Special day", entries=entries, programming=p)
        store.update(channel, draft, iso_now())
        e = ScheduleEngine.load(channel, draft, db, calendar)
        self.assertTrue(e.sources[f"@date/{key}/slot"])
        self.assertTrue(all(c.item_id != movie for c in e.sources[f"@date/{key}/slot"]))
        self.assertTrue(e.folders["/media/Videos/Course"])
        services.playout.rebuild(channel_id=channel, reset_start=False)
        preserved = db.query("SELECT * FROM airings WHERE id = ?", current.int("id"))[0]
        self.assertEqual((preserved.int("start"), preserved.int("end"), preserved.int("item_id")),
                         (current.int("start"), current.int("end"), movie))
        end_of_day = calendar.adding_days(calendar.start_of_day(clock()), 1)
        future = db.query("SELECT item_id FROM airings WHERE channel_id = ? AND start >= ? AND start < ? "
                          "AND airing_kind = 'program'", channel, current.int("end"), end_of_day)
        self.assertTrue(future)
        self.assertTrue(all(row.int("item_id") != movie for row in future))
        removed = copy.deepcopy(draft)
        removed.programming.overrides = []
        store.update(channel, removed, iso_now())
        services.playout.rebuild(channel_id=channel, reset_start=False)
        self.assertTrue(all(row.int("item_id") == movie for row in db.query(
            "SELECT item_id FROM airings WHERE channel_id = ? AND start >= ? AND airing_kind = 'program'", channel,
            current.int("end"))))

    def test_future_override_preview_matches_saved_guide_including_recurring_cursor(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        entries = [ChannelEntry(kind=EntryKind.series, refID=item_id(db, "s1"))]
        s = slot(amount=Amount.one)
        s.entry = entries[0]
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, randomStart=True,
                               templates=[DayTemplate(id="daily", slots=[s])])
        store = ChannelStore(db)
        channel = store.create(ChannelDraft(name="Preview dates", entries=entries, programming=p), iso_now())
        services.playout.rebuild(channel_id=channel)
        calendar = services.playout.calendar
        date = calendar.adding_days(calendar.start_of_day(clock()), 1)
        after = calendar.adding_days(date, 1)
        p.overrides = [DatedOverride(date=ChannelProgramming.date_key(date, calendar),
                                     template=DayTemplate(id="copy", slots=[s]))]
        preview = services.playout.preview(channel, OrderMode.custom, entries, programming=p, date=date, count=100)
        next_day = services.playout.preview(channel, OrderMode.custom, entries, programming=p, date=after, count=100)
        store.update(channel, ChannelDraft(name="Preview dates", entries=entries, programming=p), iso_now())
        services.playout.rebuild(channel_id=channel, reset_start=False)
        for day, expected in [(date, preview), (after, next_day)]:
            actual = [PlayoutService.draft(row) for row in db.query(
                "SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start", channel, day,
                calendar.adding_days(day, 1))]
            self.assertEqual(actual, expected)

    def test_dated_override_routes_persist_validate_and_remove_without_resetting_progress(self) -> None:
        db, _provider, services, clock = playout_fixture(self)
        calendar = services.playout.calendar
        entries = [ChannelEntry(kind=EntryKind.series, refID=item_id(db, "s1"))]
        s = slot(amount=Amount.one)
        s.entry = entries[0]
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, randomStart=True,
                               templates=[DayTemplate(id="daily", slots=[s])])
        store = ChannelStore(db)
        draft = ChannelDraft(name="Route overrides", entries=entries, programming=p)
        channel = store.create(draft, iso_now())
        services.playout.rebuild(channel_id=channel)
        tomorrow = calendar.adding_days(calendar.start_of_day(clock()), 1)
        after = calendar.adding_days(tomorrow, 1)
        draft = copy.deepcopy(draft)
        draft.programming.overrides = [DatedOverride(date=ChannelProgramming.date_key(tomorrow, calendar),
                                                     template=p.templates[0])]
        expected = services.playout.preview(channel, OrderMode.custom, entries, programming=draft.programming,
                                            date=after, count=100)
        server = RunningServer(self, channel_router(services))
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}", swiftjson.encode(draft)).status, 200)
        self.assertEqual(store.draft(channel).programming.overrides, draft.programming.overrides)
        actual = [PlayoutService.draft(row) for row in db.query(
            "SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start", channel, after,
            calendar.adding_days(after, 1))]
        self.assertEqual(actual, expected)
        duplicate = copy.deepcopy(draft)
        duplicate.programming.overrides += copy.deepcopy(duplicate.programming.overrides)
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}", swiftjson.encode(duplicate)).status, 400)
        self.assertEqual(len(store.draft(channel).programming.overrides), 1)
        response = server.request("POST", "/api/channels/preview",
                                  f'{{"id":{channel},"orderMode":"custom","entries":[],"date":"2026-02-30"}}')
        self.assertEqual(response.status, 400)
        removed = copy.deepcopy(draft)
        removed.programming.overrides = []
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}", swiftjson.encode(removed)).status, 200)
        self.assertEqual(store.draft(channel).programming.overrides, [])


if __name__ == "__main__":
    unittest.main()
