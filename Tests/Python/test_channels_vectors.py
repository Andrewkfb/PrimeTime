"""Byte-for-byte checks against values printed by the Swift server (`channels_swift_vectors.txt.gz`): hashes, the
seeded generator, JSON key order, calendar and DST arithmetic, order modes, the builder, the schedule engine and a
whole database scenario (refresh, save, preview, timeline, guide, XMLTV, details, renumbering)."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from primetime import swiftjson
from primetime.channels.channel_routes import PreviewRequest, generated_logo
from primetime.channels.channel_store import ChannelDraft, ChannelStore
from primetime.channels.guide_queries import GuideQueries
from primetime.channels.xmltv import XMLTV
from primetime.core.channels import ChannelList, GuideChannel, GuideResponse, OrderMode
from primetime.core.logos import GeneratedLogo, stable_hash
from primetime.programming.channel_programming import ChannelProgramming, DatedOverride, DayTemplate, \
    FillerSettings, ProgramSlot
from primetime.programming.playout_builder import AiringDraft, PlayoutBuilder
from primetime.programming.playout_service import PlayoutService
from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramCandidate, ProgramList
from primetime.programming.schedule_day import Calendar, schedule_day
from primetime.programming.schedule_engine import ScheduleEngine
from primetime.programming.seeded_random import SplitMix64, daily_seed, seeded_shuffle
from support_channels import fixture_database, read_vectors

NY = Calendar.named("America/New_York")
GMT = Calendar.gmt()


def cal(zone: str) -> Calendar:
    return GMT if zone == "GMT" else Calendar.named(zone)


def cand(item_id: int, duration: int = 300, show: str | None = None, season: int | None = 1,
         episode: int | None = None, part: str | None = None, part_number: int | None = None,
         release: str | None = None, block: str | None = None) -> ProgramCandidate:
    return ProgramCandidate(item_id=item_id, duration=duration, show_key=show or f"item:{item_id}", season=season,
                            episode=episode if episode is not None else item_id,
                            release=release if release is not None else f"{item_id:04d}", block=block,
                            part_key=part, part_number=part_number)


def slot(id: str, amount: ProgramSlot.Amount = ProgramSlot.Amount.one, minute: int | None = 0) -> ProgramSlot:  # noqa: A002
    return ProgramSlot(id=id, amount=amount, startMinute=minute)


def engine(p: ChannelProgramming, programs: list[ProgramCandidate], sources: dict | None = None,
           folders: dict | None = None, fallback: ProgramCandidate | None = None, calendar: Calendar = NY,
           channel_id: int = 1, simple_order: OrderMode = OrderMode.custom) -> ScheduleEngine:
    every: dict[str, list[ProgramCandidate]] = {}
    for template in p.all_templates:
        for item in template.slots:
            every[template.id + "/" + item.id] = programs
    every.update(sources or {})
    return ScheduleEngine(channel_id=channel_id, config=p, simple_order=simple_order, programs=programs,
                          sources=every, folders=folders or {}, fallback=fallback, calendar=calendar)


def opt(value: object) -> str:
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def dump(airings: list[AiringDraft]) -> list[str]:
    return ["|".join([str(a.start), str(a.end), str(a.item_id), str(a.seq_index), opt(a.seq_day), a.airing_kind,
                      repr(float(a.in_point)), opt(None if a.out_point is None else repr(float(a.out_point))),
                      opt(a.guide_group), opt(a.guide_title), opt(a.guide_hidden), opt(a.loop),
                      opt(a.source_template_id), opt(a.source_slot_id), opt(a.preserved_in_preview), opt(a.cursor)])
            for a in airings]


def sorted_json(value: object) -> str:
    return swiftjson.encode(value, sorted_keys=True)


def mixed() -> list[ProgramCandidate]:
    return [cand(1, 1800, show="series:A", season=1, episode=1, release="2001"),
            cand(2, 1800, show="series:A", season=2, episode=1, release="2002"),
            cand(3, 1800, show="series:A", season=1, episode=2, release="2001b"),
            cand(4, 1800, show="series:A", season=2, episode=2, release="2002b"),
            cand(10, 1800, show="series:B", season=1, episode=1, release="1999"),
            cand(11, 1800, show="series:B", season=1, episode=2, release="1999b"),
            cand(20, 1800, show="item:20", season=None, episode=None, release="1985"),
            cand(30, 1800, show="group:G", season=None, episode=1, release="2020"),
            cand(31, 1800, show="group:G", season=None, episode=2, release="2020"),
            cand(40, 1000, show="jcollection:5", season=None, episode=1, release="2010", block="jcollection:5"),
            cand(41, 1000, show="jcollection:5", season=None, episode=2, release="1990", block="jcollection:5"),
            cand(50, 900, show="series:C", season=1, episode=5, part="series:C:1:two", part_number=2, release="2015"),
            cand(51, 900, show="series:C", season=1, episode=4, part="series:C:1:two", part_number=1, release="2015"),
            cand(52, 900, show="series:C", season=None, episode=None, release="2015")]


class VectorTestCase(unittest.TestCase):
    maxDiff = 4000

    @classmethod
    def setUpClass(cls) -> None:
        cls.vectors = read_vectors()

    def section(self, name: str) -> list[str]:
        self.assertIn(name, self.vectors)
        return self.vectors[name]

    def assertLines(self, actual: list[str], expected: list[str], label: str = "") -> None:
        self.assertEqual(len(actual), len(expected), f"{label}: line count")
        for index, (got, want) in enumerate(zip(actual, expected)):
            if got != want:
                self.fail(f"{label}: line {index} differs\n  python: {got[:600]}\n  swift:  {want[:600]}")


class HashAndRandomTests(VectorTestCase):
    def test_stable_hash(self) -> None:
        texts = ["", "primetime", "héllo ✓", "primetime:1:2026-10-20", "é", "🇺🇸"]
        self.assertEqual([str(stable_hash(text)) for text in texts], self.section("stableHash"))
        self.assertEqual(stable_hash(""), 14695981039346656037)
        self.assertEqual(stable_hash("primetime"), 15823013809882154425)

    def test_splitmix_next(self) -> None:
        g = SplitMix64(0)
        self.assertEqual([str(g.next()) for _ in range(5)], self.section("splitmix next seed0"))
        g = SplitMix64(0xFFFF_FFFF_FFFF_FFFF)
        self.assertEqual([str(g.next()) for _ in range(3)], self.section("splitmix next seedmax"))
        self.assertEqual(SplitMix64(0).next(), 16294208416658607535)

    def test_splitmix_below_and_rejection(self) -> None:
        g = SplitMix64(0xDEAD_BEEF)
        bounds = [1, 2, 3, 7, 10, 1000] + [4_611_686_018_427_387_905] * 6 + [2**63 - 1, 6_148_914_691_236_517_206]
        self.assertEqual([str(g.next_below(bound)) for bound in bounds], self.section("splitmix below"))
        g = SplitMix64(12345)
        drawn = ",".join(str(g.next_below(6_148_914_691_236_517_206)) for _ in range(40))
        self.assertEqual([drawn], self.section("splitmix rejection"))

    def test_shuffle_and_daily_seed(self) -> None:
        lines = [",".join(map(str, seeded_shuffle(list(range(10)), 42))),
                 ",".join(map(str, seeded_shuffle(list(range(10)), 0))),
                 ",".join(map(str, seeded_shuffle([5], 9))),
                 ",".join(map(str, seeded_shuffle(list(range(100)), 0xFFFF_FFFF_FFFF_FFFF)))]
        self.assertEqual(lines, self.section("shuffle"))
        self.assertEqual(lines[0], "0,9,5,8,6,4,7,2,1,3")
        self.assertEqual([str(daily_seed(7, "2026-11-01")), str(daily_seed(0, "2027-01-15")),
                          format(daily_seed(1, "2026-10-20"), "x")], self.section("dailySeed"))

    def test_playout_hash(self) -> None:
        self.assertEqual([PlayoutService.hash(PlayoutBuilder(1, OrderMode.random, mixed(), NY)),
                          PlayoutService.hash(PlayoutBuilder(1, OrderMode.custom, [], NY))],
                         self.section("playout hash"))


class JSONVectorTests(VectorTestCase):
    def test_sorted_keys_use_code_point_order(self) -> None:
        keys = ["b", "a", "B", "A", "a10", "a9", "a_", "aZ", "é", "z", "daily/slot:series:12", "daily/slot:series:9",
                "Ä", "a b", "~", "@date/x"]
        self.assertEqual([sorted_json({key: index for index, key in enumerate(keys)})], self.section("sortedKeys"))

    def full_programming(self) -> ChannelProgramming:
        full = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, randomStart=True)
        s1 = slot("s1", amount=ProgramSlot.Amount.duration)
        s1.entry = ChannelEntry(kind=EntryKind.series, refID=10)
        s1.season = 1
        s1.fillerFolder = "/media/Videos"
        s1.title = 'Block "A" / é'
        full.templates = [DayTemplate(id="t", name="Every day", slots=[s1, slot("s2", minute=None)])]
        full.overrides = [DatedOverride(date="2027-01-17", template=full.templates[0])]
        full.filler.folder = "/ads"
        full.filler.fallbackItemID = 33
        return full

    def test_programming_json(self) -> None:
        lines = self.section("programming json")
        full = self.full_programming()
        self.assertEqual(sorted_json(ChannelProgramming()), lines[1])
        self.assertEqual(sorted_json(full), lines[3])
        # Swift's plain encoder has no stable key order: compare the parsed objects.
        self.assertEqual(swiftjson.loads(swiftjson.encode(ChannelProgramming()).encode()),
                         swiftjson.loads(lines[0].encode()))
        self.assertEqual(swiftjson.loads(swiftjson.encode(full).encode()), swiftjson.loads(lines[2].encode()))
        # And both decode back to the same value.
        self.assertEqual(swiftjson.decode(ChannelProgramming, swiftjson.loads(lines[2].encode())), full)

    def test_state_json(self) -> None:
        state = ScheduleEngine.State()
        state.positions = {"daily/slot:series:12": 3, "daily/slot:series:9": 1, "filler:/ads": 7}
        state.completed = {"daily/slot": "2027-01-15"}
        state.lastItem = 12
        state.randomSeedStart = 1_800_000_000
        lines = self.section("state json")
        self.assertEqual([state.encoded(), ScheduleEngine.State().encoded()], lines)
        for line in lines:
            decoded = ScheduleEngine.State.decode_cursor(line)
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded.encoded(), line)

    def test_draft_json(self) -> None:
        draft = ChannelDraft(name="Draft", entries=[ChannelEntry(kind=EntryKind.primeCollection, refID=3)])
        expected = self.section("draft json")[0]
        self.assertEqual(swiftjson.loads(swiftjson.encode(draft).encode()), swiftjson.loads(expected.encode()))


class CalendarVectorTests(VectorTestCase):
    def test_valid_dates(self) -> None:
        for line in self.section("validDate"):
            value, expected = line.split(" ")
            self.assertEqual(ChannelProgramming.valid_date(value), expected == "true", value)
        for line in self.section("validMonthDay"):
            value, expected = line.split(" ")
            self.assertEqual(ChannelProgramming.valid_month_day(value), expected == "true", value)

    def test_calendar_and_dst(self) -> None:
        instants = [1_772_946_000, 1_772_953_200, 1_772_956_799, 1_772_956_800, 1_772_960_400, 1_772_967_600,
                    1_793_505_600, 1_793_512_800, 1_793_516_400, 1_793_520_000, 1_793_595_600, 1_793_599_200,
                    1_800_000_000, 0, -1, 951_782_400, 1_772_942_400, 1_772_946_000 + 1800]
        lines = []
        for zone in ["America/New_York", "GMT", "America/Havana", "Asia/Kolkata", "Australia/Lord_Howe"]:
            c = cal(zone)
            for t in instants:
                sod = c.start_of_day(t)
                following = c.adding_days(sod, 1)
                settings = [c.setting_time(sod, h, m, 0)
                            for h, m in [(0, 0), (1, 30), (2, 0), (2, 30), (3, 0), (6, 0), (23, 59)]]
                minute, second = c.minute_second(t)
                lines.append(f"{zone} {t} {schedule_day(t, c)} {sod} {following} {','.join(map(str, settings))} "
                             f"{c.weekday(t)} {minute}:{second} {c.adding_years(sod, 1)}")
            for y, m, d, h in [(2026, 3, 8, 0), (2026, 3, 8, 2), (2026, 11, 1, 1), (2026, 11, 1, 0), (2027, 1, 15, 0),
                               (1970, 1, 1, 0)]:
                lines.append(f"{zone} from {y}-{m}-{d} {h} {c.date_from(y, m, d, h)}")
        self.assertLines(lines, self.section("calendar"), "calendar")

    def test_dst_days_in_new_york(self) -> None:
        # 2026-03-08 has 23 hours and 2026-11-01 has 25 in America/New_York.
        spring = NY.date_from(2026, 3, 8)
        self.assertEqual(NY.adding_days(spring, 1) - spring, 23 * 3600)
        self.assertEqual(NY.setting_time(spring, 2, 30), NY.date_from(2026, 3, 8, 3))
        fall = NY.date_from(2026, 11, 1)
        self.assertEqual(NY.adding_days(fall, 1) - fall, 25 * 3600)
        self.assertEqual(NY.setting_time(fall, 1, 30), 1_793_511_000)  # the first (EDT) 01:30
        self.assertEqual(schedule_day(NY.date_from(2026, 11, 1, 23, 59), NY), "2026-11-01")

    def test_half_hour(self) -> None:
        self.assertEqual([str(PlayoutBuilder.half_hour(t)) for t in [1_800_000_000, 1_800_000_600, 0, 1799, 1800, -1]],
                         self.section("halfHour"))


class TextVectorTests(VectorTestCase):
    def test_multipart(self) -> None:
        titles = ["Showdown (Part 2)", "A Part of Life", "Pilot - part 10", "Part 3", "x: PART  4 ]", "Trip [Part 1]",
                  "Ünïcode - Part 1", "Two Part 2\x85", "Big Part 99999999999999999999", "Hello part ٣",
                  "Half\xa0part 2", "End part 2\x0b", "A part\x0b2", "A part\x852", "A part\x1c2",
                  "A part 2"]
        actual = []
        for title in titles:
            result = ProgramList.multipart(title)
            actual.append("nil" if result is None else f"{result[0]}|{result[1]}")
        self.assertEqual(actual, self.section("multipart"))

    def test_logos(self) -> None:
        names = ["Heat & Lost", "  lost   in space", "émile zola", "123 go", "ß straße", "日本 テレビ", "-- --", "", "a",
                 "\U0001F600 smile"]
        lines = self.section("logos")
        actual = []
        for name in names:
            logo = GeneratedLogo.make(7, name)
            actual.append(f"{logo.initials}|{logo.color}")
        actual.append(generated_logo(101, "Heat & <Lost>"))
        self.assertEqual(actual, lines)

    def test_xmltv_time_and_text(self) -> None:
        times = [0.0, 1_800_000_000, 951_782_400, -1, 1_800_000_000.9, -86_401.5, 253_402_300_799]
        self.assertEqual([XMLTV.time(datetime.fromtimestamp(t, timezone.utc)) for t in times],
                         self.section("xmltv time"))
        self.assertEqual([XMLTV.time(t) for t in times], self.section("xmltv time"))
        text = XMLTV.text("Heat & <Lost> \x00\x08ok\U0001F600￾�\r\n\t>") + "\n" + XMLTV.attribute('a"b\'c&d')
        self.assertEqual(text, "\n".join(self.section("xmltv text")))


class BuilderVectorTests(VectorTestCase):
    def test_order_modes_and_units(self) -> None:
        lines = self.section("orders")
        expected = {line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in lines}
        for mode in OrderMode:
            self.assertEqual(",".join(str(c.item_id) for c in ProgramList.order(mixed(), mode)), expected[mode.value],
                             mode.value)
        self.assertEqual(len([line for line in lines if not line.startswith("units")]), len(OrderMode))
        for keep, name in [(True, "units"), (False, "units-noparts")]:
            units = ProgramList.play_units(mixed(), keep_parts=keep)
            self.assertEqual(",".join("+".join(str(c.item_id) for c in unit) for unit in units), expected[name])

    def test_builder(self) -> None:
        for mode in [OrderMode.random, OrderMode.custom, OrderMode.season]:
            b = PlayoutBuilder(9, mode, ProgramList.order(mixed(), mode), NY)
            start = NY.date_from(2026, 3, 7, 20)
            lines = dump(b.build(start, start + 2 * 86_400, None))
            b.random_start = True
            lines += dump(b.build(start + 77, start + 6 * 3600, None))
            lines += dump(b.build(start, start + 3 * 3600,
                                  AiringDraft(start=0, end=0, item_id=41, seq_index=3, seq_day="2026-03-07")))
            self.assertLines(lines, self.section(f"builder {mode.value}"), mode.value)


class EngineVectorTests(VectorTestCase):
    def check(self, name: str, e: ScheduleEngine, start: int, until: int, chunks: int = 0) -> None:
        lines = self.section("engine " + name)
        self.assertEqual("fingerprint " + e.fingerprint, lines[0], name)
        whole = e.build(start, until, None)
        actual = dump(whole)
        expected = [line for line in lines[1:] if not line.startswith("chunked-equal")]
        self.assertLines(actual, expected, name)
        if chunks > 0:
            built: list[AiringDraft] = []
            step = (until - start) // chunks
            for index in range(chunks):
                end = until if index == chunks - 1 else start + (index + 1) * step
                built += e.build(built[-1].end if built else start, end, built[-1] if built else None)
            self.assertEqual(lines[-1], "chunked-equal true")
            self.assertEqual(built, whole, name + " chunked")

    def test_simple_filler(self) -> None:
        p = ChannelProgramming()
        p.filler.folder = "/ads"
        p.filler.order = FillerSettings.Order.ordered
        items = [cand(1, part="two", part_number=1), cand(2, part="two", part_number=2), cand(3)]
        self.check("simple-filler", engine(p, items, folders={"/ads": [cand(9, 30)]}, calendar=GMT),
                   1_792_368_000, 1_792_368_000 + 86_400, 3)

    def test_simple_random_dst(self) -> None:
        p = ChannelProgramming()
        p.filler.folder = "/ads"
        p.filler.placement = FillerSettings.Placement.both
        p.filler.clips = 2
        p.filler.padding = FillerSettings.Padding.halfHour
        items = [cand(n, 1200 + n * 61, show="series:x" if n % 3 == 0 else None, episode=n) for n in range(1, 31)]
        ads = [cand(n, 15 + n % 7 * 11) for n in range(100, 105)]
        start = NY.date_from(2026, 3, 7)
        self.check("simple-random-dst", engine(p, items, folders={"/ads": ads}, calendar=NY, channel_id=4,
                                               simple_order=OrderMode.random), start, start + 3 * 86_400, 5)

    def random_start_items(self) -> tuple[ChannelProgramming, list[ProgramCandidate], list[ProgramCandidate]]:
        p = ChannelProgramming(randomStart=True)
        p.filler.folder = "/ads"
        p.filler.amount = FillerSettings.Amount.minutes
        p.filler.minutes = 3
        p.filler.trim = False
        items = [cand(1, 2000, show="series:s", season=1, episode=1, part="series:s:1:a", part_number=1),
                 cand(2, 2100, show="series:s", season=1, episode=2, part="series:s:1:a", part_number=2),
                 cand(3, 1700, show="series:s", season=1, episode=3)] + [cand(n, 1500 + n * 13) for n in range(4, 21)]
        return p, items, [cand(100, 50), cand(101, 70), cand(102, 400)]

    def test_simple_random_start_fallback(self) -> None:
        p, items, ads = self.random_start_items()
        start = NY.date_from(2026, 10, 31, 22, 13)
        self.check("simple-randomstart-fallback",
                   engine(p, items, folders={"/ads": ads}, fallback=cand(200, 45), calendar=NY, channel_id=12,
                          simple_order=OrderMode.random), start, start + 2 * 86_400, 4)

    def test_simple_season_without_parts(self) -> None:
        p, items, ads = self.random_start_items()
        p.keepPartsTogether = False
        start = NY.date_from(2026, 10, 31, 22, 13)
        self.check("simple-season-noparts",
                   engine(p, ProgramList.order(items, OrderMode.season), folders={"/ads": ads}, calendar=NY,
                          channel_id=12, simple_order=OrderMode.season), start, start + 86_400, 2)

    def programmed(self) -> tuple[ChannelProgramming, list[ProgramCandidate], dict, dict]:
        Amount, Order = ProgramSlot.Amount, ProgramSlot.Order
        p = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, randomStart=True)
        p.filler.folder = "/ads"
        p.filler.padding = FillerSettings.Padding.quarterHour
        p.filler.fallbackItemID = 200
        a = slot("a", Amount.duration, 0)
        a.minutes, a.order, a.guide, a.title = 120, Order.shuffle, ProgramSlot.Guide.block, "Morning block"
        a.entry = ChannelEntry(kind=EntryKind.series, refID=10)
        b = slot("b", Amount.count, 150)
        b.count, b.order, b.skipIfLate, b.rotation = 2, Order.inOrder, True, ProgramSlot.Rotation.ordered
        c = slot("c", Amount.untilNext, 90)
        c.order, c.tail = Order.random, ProgramSlot.Tail.filler
        d = slot("d", Amount.all, None)
        d.order, d.rotation, d.guide = Order.seasonEpisode, ProgramSlot.Rotation.shuffled, ProgramSlot.Guide.hidden
        e = slot("e", Amount.duration, 1200)
        e.minutes, e.trim, e.tail, e.filler, e.fillerFolder = 90, True, ProgramSlot.Tail.offAir, \
            ProgramSlot.Filler.folder, "/promos"
        f = slot("f", Amount.untilNext, 1350)
        f.order, f.tail, f.filler = Order.shuffleShows, ProgramSlot.Tail.filler, ProgramSlot.Filler.none
        weekday = DayTemplate(id="weekday", name="Weekday", match=DayTemplate.Match.weekdays, slots=[a, b, c, d, e, f])
        g = slot("g", Amount.episodeParts, 360)
        g.order = Order.season
        h = slot("h", Amount.count, 600)
        h.count, h.order, h.discardAttempts, h.minutes = 3, Order.miniMarathon, 2, 30
        i = slot("i", Amount.duration, 750)
        i.minutes, i.order, i.discardAttempts = 45, Order.show, 3
        weekend = DayTemplate(id="weekend", name="Weekend", match=DayTemplate.Match.weekends, slots=[g, h, i])
        p.templates = [weekday, weekend]
        p.overrides = [DatedOverride(date="2026-11-02", template=weekend)]
        items = []
        for show in range(4):
            for season in (1, 2):
                for ep in range(1, 5):
                    item_id = show * 100 + season * 10 + ep
                    parted = ep <= 2 and show == 1
                    items.append(cand(item_id, 1300 + item_id % 17 * 97, show=f"series:{show}", season=season,
                                      episode=ep, part=f"series:1:{season}:pt" if parted else None,
                                      part_number=ep if parted else None,
                                      release=f"20{10 + show}-0{season}-{10 + ep}"))
        items += [cand(900 + n, 700 + n * 333, show="group:9", season=None, episode=n) for n in range(1, 7)]
        ads = [cand(n, 20 + n % 5 * 13) for n in range(100, 107)]
        folders = {"/ads": ads, "/promos": [cand(300, 61), cand(301, 125)]}
        sources = {"weekday/a": [c for c in items if c.show_key == "series:1"],
                   "weekday/b": [c for c in items if c.show_key.startswith("series:") and c.season == 2]}
        return p, items, sources, folders

    def test_programmed_across_dst(self) -> None:
        p, items, sources, folders = self.programmed()
        for zone in ["America/New_York", "GMT"]:
            c = cal(zone)
            for y, m, d in [(2026, 3, 6), (2026, 10, 30)]:
                start = c.date_from(y, m, d, 1, 7)
                with self.subTest(zone=zone, month=m):
                    self.check(f"programmed {zone} {y}-{m}",
                               engine(p, items, sources=sources, folders=folders, fallback=cand(200, 45), calendar=c,
                                      channel_id=3), start, start + 5 * 86_400, 5)

    def test_programmed_variants(self) -> None:
        p, items, sources, folders = self.programmed()
        import copy
        shuffled = copy.deepcopy(p)
        shuffled.shuffleSlots, shuffled.randomStart = True, False
        shuffled.filler.order, shuffled.filler.placement = FillerSettings.Order.ordered, FillerSettings.Placement.before
        self.check("programmed shuffleSlots", engine(shuffled, items, sources=sources, folders=folders, calendar=NY,
                                                     channel_id=5), 1_792_368_000, 1_792_368_000 + 3 * 86_400, 3)
        none = copy.deepcopy(p)
        none.templates = [DayTemplate(id="w", match=DayTemplate.Match.chosen, days=[1, 4],
                                      slots=[slot("x", ProgramSlot.Amount.untilNext, 300)])]
        none.overrides = []
        self.check("programmed chosen", engine(none, items[:5], calendar=NY, channel_id=6),
                   1_792_368_000, 1_792_368_000 + 4 * 86_400)
        yearly = copy.deepcopy(none)
        yearly.templates = [DayTemplate(id="y", match=DayTemplate.Match.yearly, dateStart="12-30", dateEnd="01-02",
                                        slots=[slot("x", ProgramSlot.Amount.count, 0)])]
        start = NY.date_from(2026, 12, 29)
        self.check("programmed yearly", engine(yearly, items[:3], calendar=NY, channel_id=6), start, start + 5 * 86_400)
        self.check("simple empty", engine(ChannelProgramming(), [], calendar=NY), 1_800_000_000, 1_800_003_000)
        filler = ChannelProgramming()
        filler.filler.folder = "/ads"
        self.check("simple empty filler", engine(filler, [], folders={"/ads": folders["/ads"]},
                                                 fallback=cand(200, 45), calendar=NY), 1_800_000_000, 1_800_003_000)

    def test_golden_start(self) -> None:
        self.assertEqual([str(NY.date_from(2026, 11, 1, 0))], self.section("playout golden"))


class DatabaseScenarioTests(VectorTestCase):
    """The Swift probe's database scenario, step for step."""

    def test_scenario(self) -> None:
        db = fixture_database()
        store = ChannelStore(db)
        clock = [1_800_000_600.0]
        playout = PlayoutService(db, calendar=NY, now=lambda: clock[0])
        created = "2027-01-01T00:00:00Z"
        E = ChannelEntry
        pa = ChannelProgramming()
        pa.filler.folder = "/media/Videos/Course"
        pa.filler.clips = 2
        a = store.create(ChannelDraft(name="Movies & Lost", number=101, favorite=True, groupIDs=[1, 2, 1],
                                      entries=[E(kind=EntryKind.movie, refID=1), E(kind=EntryKind.series, refID=10),
                                               E(kind=EntryKind.movie, refID=3)], programming=pa), created)
        b = store.create(ChannelDraft(name="Random", number=102, orderMode=OrderMode.random,
                                      entries=[E(kind=EntryKind.movie, refID=1), E(kind=EntryKind.movie, refID=3),
                                               E(kind=EntryKind.movie, refID=4), E(kind=EntryKind.series, refID=20),
                                               E(kind=EntryKind.videoGroup, refID=1)]), created)
        pc = ChannelProgramming(mode=ChannelProgramming.Mode.programmed, randomStart=True)
        pc.filler.folder = "/media/Videos"
        pc.filler.padding = FillerSettings.Padding.quarterHour
        pc.filler.fallbackItemID = 33
        c1 = slot("s1", ProgramSlot.Amount.duration, 0)
        c1.minutes, c1.order, c1.guide, c1.title = 120, ProgramSlot.Order.shuffle, ProgramSlot.Guide.block, "Lost block"
        c1.entry = E(kind=EntryKind.series, refID=10)
        c2 = slot("s2", ProgramSlot.Amount.count, 150)
        c2.count, c2.order, c2.skipIfLate = 2, ProgramSlot.Order.inOrder, True
        c2.entry = E(kind=EntryKind.videoGroup, refID=1)
        c3 = slot("s3", ProgramSlot.Amount.untilNext, 1200)
        c3.order = ProgramSlot.Order.random
        wd = DayTemplate(id="weekday", name="Weekday", match=DayTemplate.Match.weekdays, slots=[c1, c2, c3])
        c4 = slot("w1", ProgramSlot.Amount.untilNext, 360)
        c4.rotation, c4.order, c4.tail = ProgramSlot.Rotation.shuffled, ProgramSlot.Order.seasonEpisode, \
            ProgramSlot.Tail.filler
        we = DayTemplate(id="weekend", name="Weekend", match=DayTemplate.Match.weekends, slots=[c4])
        pc.templates = [wd, we]
        pc.overrides = [DatedOverride(date="2027-01-17", template=wd)]
        centries = [E(kind=EntryKind.series, refID=10), E(kind=EntryKind.videoGroup, refID=1),
                    E(kind=EntryKind.movie, refID=3), E(kind=EntryKind.series, refID=20)]
        c = store.create(ChannelDraft(name="Programmed", number=103, entries=centries, programming=pc), created)
        store.create(ChannelDraft(name="Collection", number=104, orderMode=OrderMode.releaseDate,
                                  entries=[E(kind=EntryKind.collection, refID=1)]), created)
        store.create(ChannelDraft(name="Season", number=105, logoURL=" https://example.com/logo.png ",
                                  orderMode=OrderMode.season,
                                  entries=[E(kind=EntryKind.series, refID=10), E(kind=EntryKind.series, refID=20),
                                           E(kind=EntryKind.videoGroup, refID=2)]), created)
        store.create(ChannelDraft(name="Empty", number=106), created)
        store.create(ChannelDraft(name="Unfollowed", number=107, orderMode=OrderMode.show,
                                  entries=[E(kind=EntryKind.collection, refID=1), E(kind=EntryKind.episode, refID=23),
                                           E(kind=EntryKind.video, refID=33)], followCollectionOrder=False), created)

        def table() -> list[str]:
            lines = [f"hash {row.int('id')} {row.string('program_hash') or 'nil'}"
                     for row in db.query("SELECT id, program_hash FROM channels ORDER BY id")]
            columns = ["id", "channel_id", "start", "end", "item_id", "seq_index", "seq_day", "airing_kind", "in_point",
                       "out_point", "guide_group", "guide_title", "guide_hidden", "loop", "cursor"]
            for row in db.query("SELECT * FROM airings ORDER BY channel_id, start"):
                values = []
                for key in columns:
                    value = row[key]
                    values.append("nil" if value is None else repr(value) if isinstance(value, float) else str(value))
                lines.append("|".join(values))
            return lines

        candidates = []
        for channel_id in range(1, 8):
            draft = store.draft(channel_id)
            programs = ProgramList.expand(draft.entries, db, follow_collection_order=draft.followCollectionOrder)
            candidates.append(f"channel {channel_id} " + ",".join(
                f"{p.item_id}:{p.duration}:{p.show_key}:{opt(p.season)}:{opt(p.episode)}:{p.release}:{opt(p.block)}:"
                f"{opt(p.part_key)}:{opt(p.part_number)}" for p in programs))
        self.assertLines(candidates, self.section("db candidates"), "candidates")

        playout.refresh_all()
        self.assertLines(table(), self.section("db refresh1"), "refresh1")
        clock[0] += 5000
        playout.refresh_all()
        self.assertLines(table(), self.section("db refresh2"), "refresh2")
        clock[0] += 1234
        edited = store.draft(a)
        edited.entries = [E(kind=EntryKind.movie, refID=1), E(kind=EntryKind.series, refID=10),
                          E(kind=EntryKind.movie, refID=4)]
        edited.programming.filler.clips = 1
        playout.save_channel(a, edited, "2027-01-15T10:00:00Z")
        cosmetic = store.draft(b)
        cosmetic.name, cosmetic.favorite = "Random renamed", True
        playout.save_channel(b, cosmetic, "2027-01-15T10:00:00Z")
        self.assertLines(table(), self.section("db save"), "save")

        selected = NY.date_from(2027, 1, 18)
        self.assertLines(dump(playout.preview(c, OrderMode.custom, centries, programming=pc, date=selected, count=30)),
                         self.section("db preview"), "preview")
        self.assertLines(dump(playout.preview(c, OrderMode.custom, centries, programming=pc, count=30)),
                         self.section("db preview today"), "preview today")
        self.assertLines(dump(playout.preview(None, OrderMode.random, centries)), self.section("db preview simple"),
                         "preview simple")

        request = PreviewRequest(id=c, orderMode=OrderMode.custom, entries=centries, followCollectionOrder=None,
                                 programming=pc, date="2027-01-17")
        timelines = [sorted_json(playout.timeline(request))]
        request.date = None
        timelines.append(sorted_json(playout.timeline(request)))
        request.id, request.date = None, "2027-01-15"
        timelines.append(sorted_json(playout.timeline(request)))
        self.assertLines(timelines, self.section("db timeline"), "timeline")

        guide = GuideQueries(db)
        start = int(clock[0])
        end = start + 4 * 3600
        merged = guide.airings(list(range(1, 8)), start, end, merged=True)
        raw = guide.airings(list(range(1, 8)), start, end)
        lines = [f"merged {i} " + sorted_json(merged.get(i, [])) for i in range(1, 8)]
        lines += [f"raw {i} " + sorted_json(raw.get(i, [])) for i in range(1, 8)]
        summaries = store.summaries()
        lines.append(sorted_json(ChannelList(channels=summaries, groups=store.groups())))
        lines += [sorted_json(guide.now(channel, clock[0])) for channel in summaries]
        lines.append(sorted_json(guide.upcoming(c, start, 5)))
        self.assertLines(lines, self.section("db guide"), "guide")

        moment = datetime.fromtimestamp(clock[0], timezone.utc)
        response = GuideResponse(from_=moment, to=datetime.fromtimestamp(clock[0] + 4 * 3600, timezone.utc),
                                 totalChannels=len(summaries),
                                 channels=[GuideChannel(channel=s, airings=merged.get(s.id, [])) for s in summaries])
        self.assertLines(XMLTV.render(response, "http://nas:8080").split("\n")[:-1], self.section("db xmltv"), "xmltv")

        details = [sorted_json(store.detail(i, "2027-01-15")) for i in range(1, 8)]
        self.assertLines(details, self.section("db detail"), "detail")
        renumber = [sorted_json(store.renumber_plan(None, 102, 2)), sorted_json(store.renumber_plan(1, 998, 1)),
                    sorted_json(store.channels_using(EntryKind.movie, 1)), str(store.next_free_number())]
        self.assertLines(renumber, self.section("db renumber"), "renumber")


if __name__ == "__main__":
    unittest.main()
