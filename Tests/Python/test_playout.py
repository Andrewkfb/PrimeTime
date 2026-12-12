"""Port of `PlayoutTests.swift`, plus the playout parts of `HardeningTests.swift` and `M9Tests.swift`."""
from __future__ import annotations

import json
import os
import time
import unittest

from primetime import swiftjson
from primetime.channels.channel_store import ChannelDraft, ChannelStore
from primetime.channels.guide_queries import GuideQueries
from primetime.core.channels import OrderMode
from primetime.core.logos import stable_hash
from primetime.programming.playout_builder import AiringDraft, PlayoutBuilder
from primetime.programming.playout_service import PlayoutService
from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramCandidate, ProgramList
from primetime.programming.seeded_random import SplitMix64, daily_seed, seeded_shuffle
from primetime.util import iso_now
from support import RunningServer, test_database
from support_channels import channel_router, item_id, new_york, playout_fixture, requires

CONTRACTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Contracts")


def program(item: int, show: str, season: int | None = None, episode: int | None = None, release: str = "~",
            duration: int = 1800) -> ProgramCandidate:
    return ProgramCandidate(item_id=item, duration=duration, show_key=show, season=season, episode=episode,
                            release=release)


# Show A: 4 episodes over two seasons, listed out of order. Show B: 2 episodes. A movie and a two-video group.
CANDIDATES = [
    program(1, "series:A", 1, 1, "2001"),
    program(2, "series:A", 2, 1, "2002"),
    program(3, "series:A", 1, 2, "2001b"),
    program(4, "series:A", 2, 2, "2002b"),
    program(10, "series:B", 1, 1, "1999"),
    program(11, "series:B", 1, 2, "1999b"),
    program(20, "item:20", release="1985"),
    program(30, "group:G", episode=1, release="2020"),
    program(31, "group:G", episode=2, release="2020"),
]


def ids(mode: OrderMode) -> list[int]:
    return [c.item_id for c in ProgramList.order(CANDIDATES, mode)]


class PlayoutTests(unittest.TestCase):
    def test_split_mix_is_stable_across_platforms(self) -> None:
        generator = SplitMix64(0)
        self.assertEqual(generator.next(), 0xE220_A839_7B1D_CDAF)
        self.assertEqual(generator.next(), 0x6E78_9E6A_A1B9_65F4)
        values = list(range(1, 11))
        self.assertEqual(seeded_shuffle(values, 42), seeded_shuffle(values, 42))
        self.assertNotEqual(seeded_shuffle(values, 42), seeded_shuffle(values, 43))
        self.assertEqual(set(seeded_shuffle(values, 7)), set(values))
        self.assertEqual(stable_hash("primetime"), stable_hash("primetime"))
        self.assertNotEqual(daily_seed(1, "2026-10-20"), daily_seed(1, "2026-10-21"))

    def test_order_modes(self) -> None:
        self.assertEqual(ids(OrderMode.custom), [1, 2, 3, 4, 10, 11, 20, 30, 31])
        self.assertEqual(ids(OrderMode.random), ids(OrderMode.custom))  # shuffled per day by the builder
        self.assertEqual(ids(OrderMode.releaseDate), [20, 10, 11, 1, 3, 2, 4, 30, 31])
        self.assertEqual(ids(OrderMode.show), [1, 3, 2, 4, 10, 11, 20, 30, 31])
        # A season 1, B season 1, the movie, the group; then A season 2.
        self.assertEqual(ids(OrderMode.season), [1, 3, 10, 11, 20, 30, 31, 2, 4])
        # Interleaved by (season, episode); the group's videos and the movie count as season 1.
        self.assertEqual(ids(OrderMode.seasonEpisode), [1, 10, 20, 30, 3, 11, 31, 2, 4])
        self.assertEqual(ids(OrderMode.miniMarathon), [1, 3, 2, 10, 11, 20, 30, 31, 4])

    def test_builder_plays_back_to_back_and_resumes(self) -> None:
        calendar = new_york()
        builder = PlayoutBuilder(1, OrderMode.custom, ProgramList.order(CANDIDATES, OrderMode.custom), calendar)
        start = 1_800_000_000
        airings = builder.build(start, start + 6 * 3600, None)
        self.assertEqual(len(airings), 12)
        self.assertEqual(airings[0].start, start)
        self.assertTrue(all(a.end == b.start for a, b in zip(airings, airings[1:])))
        self.assertEqual([a.item_id for a in airings[:10]], [1, 2, 3, 4, 10, 11, 20, 30, 31, 1])  # cycles
        self.assertGreaterEqual(airings[-1].end, start + 6 * 3600)

        # Resuming continues after the same item, even if the list changed around it.
        resumed = builder.build(0, 3600, AiringDraft(start=0, end=0, item_id=11, seq_index=99, seq_day=None))
        self.assertEqual(resumed[0].item_id, 20)
        edited = PlayoutBuilder(1, OrderMode.custom, [CANDIDATES[6], CANDIDATES[4], CANDIDATES[5]], calendar)
        self.assertEqual(edited.build(0, 60, AiringDraft(start=0, end=0, item_id=10, seq_index=4, seq_day=None))[0]
                         .item_id, 11)
        # A removed item continues from its old position.
        self.assertEqual(edited.build(0, 60, AiringDraft(start=0, end=0, item_id=999, seq_index=0, seq_day=None))[0]
                         .item_id, 10)
        self.assertEqual(PlayoutBuilder(1, OrderMode.custom, [], calendar).build(0, 100, None), [])

    def test_random_reshuffles_each_local_day_deterministically(self) -> None:
        calendar = new_york()
        many = [program(n, f"item:{n}", duration=3600) for n in range(1, 41)]
        builder = PlayoutBuilder(7, OrderMode.random, many, calendar)
        midnight = calendar.date_from(2026, 10, 21)
        first = builder.build(midnight, midnight + 2 * 86_400, None)
        self.assertEqual(first, builder.build(midnight, midnight + 2 * 86_400, None))
        day1 = [a.item_id for a in first if a.seq_day == "2026-10-21"]
        day2 = [a.item_id for a in first if a.seq_day == "2026-10-22"]
        self.assertEqual((len(day1), len(day2)), (24, 24))
        self.assertNotEqual(day1, day2)
        self.assertEqual(len(set(day1)), 24)  # no repeats within a day while the list lasts
        # Rebuilding mid-day continues that day's shuffle.
        resumed = builder.build(first[5].end, first[5].end + 3600, first[5])
        self.assertEqual(resumed[0].item_id, first[6].item_id)

    def test_playout_rebuilds_keep_the_current_airing(self) -> None:
        from support_library import MOVIES, SLOW_FILE, VIDEOS, video
        from primetime.providers.library_provider import ProviderItemKind
        db, provider, services, clock = playout_fixture(self)
        store = ChannelStore(db)
        group_id = db.query("SELECT id FROM video_groups WHERE name = 'Course'")[0].int("id")
        channel = store.create(ChannelDraft(name="Course", entries=[ChannelEntry(kind=EntryKind.videoGroup,
                                                                                 refID=group_id)]), iso_now())
        services.playout.rebuild(channel_id=channel)

        airings = db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start", channel)
        first = airings[0]
        self.assertEqual(first.int("start"), 1_800_000_000 - 1_800_000_000 % 1800)  # the current half hour
        self.assertGreaterEqual(airings[-1].int("end"), int(clock()) + 7 * 86_400)
        self.assertTrue(all(a.int("end") == b.int("start") for a, b in zip(airings, airings[1:])))
        self.assertEqual([a.int("item_id") for a in airings[:3]],
                         [item_id(db, "v1"), item_id(db, "v2"), item_id(db, "v10")])

        # Mid-airing edit: add a movie. What's on now keeps playing; the rest is rebuilt after it.
        clock.advance(60)
        now = int(clock())
        current = db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ?", channel, now, now)[0]
        heat = item_id(db, "m1")
        store.update(channel, ChannelDraft(name="Course", entries=[
            ChannelEntry(kind=EntryKind.videoGroup, refID=group_id), ChannelEntry(kind=EntryKind.movie, refID=heat)]),
            iso_now())
        services.playout.rebuild(channel_id=channel)
        after = db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? ORDER BY start LIMIT 5", channel, now)
        self.assertEqual(after[0].int("id"), current.int("id"))
        self.assertIn(heat, [row.int("item_id") for row in after])

        # A refresh with nothing changed only extends; a sync that drops an item rebuilds without it.
        count = db.query("SELECT COUNT(*) AS n FROM airings")[0].int("n")
        services.playout.refresh_all()
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM airings")[0].int("n"), count)
        movie = video("m1", "/media/Movies/Heat (1995).mp4", size=len(SLOW_FILE))
        movie.kind = ProviderItemKind.movie
        movie.container = "avi"  # now fails the tuner format check
        provider.set(libraries=[MOVIES, VIDEOS], items={"lib-movies": [movie], "lib-videos": provider.items_in(VIDEOS)})
        services.sync.run_full("test")
        future = [row.int("item_id") for row in db.query(
            "SELECT item_id FROM airings WHERE channel_id = ? AND start > ?", channel, now)
            if row.int("item_id") is not None]
        self.assertTrue(future)
        self.assertNotIn(heat, future)

    def test_channel_and_guide_routes(self) -> None:
        db, _provider, services, _clock = playout_fixture(self)
        heat, series = item_id(db, "m1"), item_id(db, "s1")
        server = RunningServer(self, channel_router(services, library=True))

        group_id = server.request("POST", "/api/channel-groups", '{"name":"Movies"}').json()["id"]
        response = server.request("POST", "/api/channels", json.dumps({
            "name": "Heat & Lost", "favorite": True, "groupIDs": [group_id],
            "entries": [{"kind": "movie", "refID": heat}, {"kind": "series", "refID": series}]}))
        detail = response.json()
        self.assertEqual(detail["channel"]["number"], 101)
        self.assertEqual(detail["channel"]["logoURL"], f"/api/channels/{detail['channel']['id']}/logo")
        self.assertEqual([entry["status"] for entry in detail["entries"]], ["ok", "ok"])
        channel = detail["channel"]["id"]
        response = server.request("POST", "/api/channels", '{"name":"Clash","number":101}')
        self.assertEqual(response.status, 400)
        self.assertIn("already Heat & Lost", response.text)
        self.assertEqual(server.request("POST", "/api/channels", '{"name":"  ","number":5}').status, 400)
        copy_detail = server.request("POST", f"/api/channels/{channel}/duplicate").json()
        self.assertEqual((copy_detail["channel"]["name"], copy_detail["channel"]["number"]),
                         ("Heat & Lost (copy)", 102))
        copy_id = copy_detail["channel"]["id"]

        response = server.request("GET", "/api/guide?favorites=1&from=1800000000&to=1800010800")
        guide = response.json()
        self.assertEqual([c["channel"]["id"] for c in guide["channels"]], [channel, copy_id])
        airings = guide["channels"][0]["airings"]
        self.assertEqual(airings[0]["title"], "Heat")
        self.assertNotIn("streamURL", response.text)
        self.assertEqual(airings[1]["title"], "Lost")
        self.assertEqual(airings[1]["subtitle"], "S1 E1 · Pilot")

        response = server.request("GET", "/api/guide.xml?favorites=1&from=1800000000&days=1",
                                  headers={"Host": "nas:8080"})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header("Content-Type"), "application/xml; charset=utf-8")
        xml = response.text
        self.assertIn(f'<channel id="primetime.{channel}">', xml)
        self.assertIn(f'<channel id="primetime.{copy_id}">', xml)
        self.assertIn("<title>Heat</title>", xml)
        self.assertIn("<title>Lost</title>", xml)
        self.assertIn("<sub-title>S1 E1 · Pilot</sub-title>", xml)
        self.assertIn("Heat &amp; Lost", xml)
        self.assertNotIn("http://fake/", xml)
        self.assertEqual(server.request("GET", "/api/guide.xml?days=8").status, 400)
        guide = server.request("GET", f"/api/guide?group={group_id}&offset=1&limit=1").json()
        self.assertEqual(guide["totalChannels"], 2)
        self.assertEqual([c["channel"]["id"] for c in guide["channels"]], [copy_id])
        self.assertEqual(server.request("GET", "/api/now?channel=101").status, 200)

        result = server.request("POST", "/api/channels/renumber",
                                json.dumps({"groupID": group_id, "start": 102, "step": 1, "apply": True})).json()
        # Both channels are in the group, so 101→102 and 102→103 don't conflict with each other.
        self.assertTrue(result["applied"])
        self.assertEqual([change["to"] for change in result["changes"]], [102, 103])
        server.request("POST", "/api/channels", '{"name":"Other","number":104}')
        result = server.request("POST", "/api/channels/renumber",
                                json.dumps({"groupID": group_id, "start": 103, "step": 1, "apply": True})).json()
        self.assertFalse(result["applied"])
        self.assertEqual(result["changes"][-1]["conflict"], "104 Other")
        self.assertEqual(server.request("DELETE", f"/api/channel-groups/{group_id}").status, 204)
        self.assertEqual(server.request("GET", f"/api/channels/{channel}").json()["channel"]["groupIDs"], [])

        # Logos: generated by default, uploads limited by type and size.
        response = server.request("GET", f"/api/channels/{channel}/logo")
        self.assertEqual(response.header("Content-Type"), "image/svg+xml")
        self.assertIn(">HL<", response.text)
        self.assertEqual(server.request("PUT", f"/api/channels/{channel}/logo", b"<html>",
                                        {"Content-Type": "text/html"}).status, 415)
        summary = server.request("PUT", f"/api/channels/{channel}/logo", bytes([0x89, 0x50, 0x4E, 0x47]),
                                 {"Content-Type": "image/png"}).json()
        self.assertTrue(summary["logoURL"].startswith(f"/api/channels/{channel}/logo?v="))
        response = server.request("GET", f"/api/channels/{channel}/logo")
        self.assertEqual(response.header("Content-Type"), "image/png")
        self.assertEqual(response.body, bytes([0x89, 0x50, 0x4E, 0x47]))
        self.assertEqual(server.request("DELETE", f"/api/channels/{channel}/logo").status, 200)

        # Preview of an unsaved draft, and the library's "used by".
        listing = server.request("POST", "/api/channels/preview", json.dumps(
            {"orderMode": "custom", "entries": [{"kind": "series", "refID": series}]})).json()
        self.assertEqual(len(listing["airings"]), 10)
        self.assertTrue(all(airing["title"] == "Lost" for airing in listing["airings"]))
        item = server.request("GET", f"/api/library/items/{item_id(db, 'e1')}").json()
        self.assertEqual(item["usedBy"], ["102 Heat & Lost", "103 Heat & Lost (copy)"])
        self.assertEqual(server.request("GET", "/api/library/search?kind=episode&q=P").json()["results"], [])
        page = server.request("GET", "/api/library/search?kind=episode&q=Pi").json()
        self.assertEqual([result["title"] for result in page["results"]], ["Pilot"])
        self.assertEqual(server.request("DELETE", f"/api/channels/{channel}").status, 204)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM airings WHERE channel_id = ?", channel)[0].int("n"), 0)


class HardeningPlayoutTests(unittest.TestCase):
    """The playout cases of `HardeningTests.swift`."""

    def test_playout_golden_across_platforms_and_dst(self) -> None:
        calendar = new_york()
        programs = [ProgramCandidate(item_id=n, duration=3600 + n * 17, show_key=f"item:{n}", season=None,
                                     episode=None, release="2000") for n in range(1, 10)]
        builder = PlayoutBuilder(7, OrderMode.random, programs, calendar)
        start = calendar.date_from(2026, 11, 1, 0)
        rows = builder.build(start, start + 3 * 86_400, None)
        text = "\n".join(f"{r.start},{r.end},{r.item_id},{r.seq_index},{r.seq_day or ''}" for r in rows) + "\n"
        with open(os.path.join(CONTRACTS, "playout-golden.txt"), encoding="utf-8", newline="") as handle:
            self.assertEqual(handle.read(), text)

    def test_fifty_channel_performance_measurement(self) -> None:
        db = test_database()
        for n in range(1, 41):
            db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks) "
                   "VALUES (?, ?, 'movie', 'Movie', 'Movie', 'now', ?)", n, f"movie{n}", (1200 + n * 30) * 10_000_000)
        entries = [ChannelEntry(kind=EntryKind.movie, refID=n) for n in range(1, 41)]
        channels = []
        store = ChannelStore(db)
        for number in range(1, 51):
            draft = ChannelDraft(name=f"Channel {number}", number=number, orderMode=OrderMode.random, entries=entries)
            if number > 25:
                from primetime.programming.channel_programming import ChannelProgramming
                draft.programming.mode = ChannelProgramming.Mode.programmed
            channels.append(store.create(draft, iso_now()))
        playout = PlayoutService(db, now=lambda: 1_800_000_000)
        began = time.monotonic()
        playout.refresh_all()
        build_seconds = time.monotonic() - began
        began = time.monotonic()
        guide = GuideQueries(db).airings(channels, 1_800_000_000, 1_800_086_400, merged=True)
        size = len(swiftjson.encode(guide))
        guide_seconds = time.monotonic() - began
        self.assertEqual(len(guide), 50)
        horizon = db.query("SELECT MIN(last) AS horizon FROM (SELECT MAX(end) AS last FROM airings "
                           "GROUP BY channel_id)")[0].int("horizon")
        self.assertGreaterEqual(horizon or 0, 1_800_000_000 + 7 * 86400)
        # NAS budgets are deliberately unset until measured; setting them makes the measurement a gate.
        build_limit = os.environ.get("PRIMETIME_BUILD_BUDGET_SECONDS")
        if build_limit:
            self.assertLessEqual(build_seconds, float(build_limit))
        guide_limit = os.environ.get("PRIMETIME_GUIDE_BUDGET_SECONDS")
        if guide_limit:
            self.assertLessEqual(guide_seconds, float(guide_limit))
        self.assertGreater(size, 0)


@requires("primetime.collections.collection_store", "primetime.rules.rule_engine", "primetime.sync.video_hierarchy")
class NestedProgramListTests(unittest.TestCase):
    """The channel, collection and ProgramList parts of `M9Tests.nestedMigrationPreservesReferencesAndSubtreeScheduling`.
    Swift starts from a schema-7 database, which the Python server refuses by design; like `test_m9.py` this builds
    the same groups on schema 12 and runs the hierarchy rebuild the migration would."""

    def test_nested_groups_preserve_references_and_subtree_scheduling(self) -> None:
        from primetime.collections.collection_store import CollectionDraft, CollectionEntry, CollectionStore
        from primetime.rules.rule_engine import RuleIndex
        from primetime.sync.video_hierarchy import VideoHierarchy

        db = test_database()
        db.run("INSERT INTO libraries (id, provider_id, name, kind, locations) "
               "VALUES (1, 'videos', 'Videos', 'homevideos', '[\"/videos\"]')")
        db.run("INSERT INTO video_groups (id, library_id, name, path, numbered_course, favorite, root_id) "
               "VALUES (42, 1, 'Course', '/videos/Course', 1, 1, 42)")
        for number, name in [(1, "2 Intro.mp4"), (2, "Part_A/10 End.mp4"), (3, "Part_A/3 More.mp4"),
                             (4, "PartXA/4 Other.mp4")]:
            db.run("""
                INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id,
                  relative_path, group_order, runtime_ticks, problems, synced_at)
                VALUES (?, ?, 'video', 1, ?, ?, ?, 42, ?, ?, 600000000, '', 'fixture')
                """, number, f"v{number}", name, name, "/videos/Course/" + name, name, number)
        db.run("INSERT INTO video_groups (id, library_id, name, path, root_id) "
               "VALUES (43, 1, 'Loose Videos', '/videos', 43)")
        db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, "
               "relative_path, group_order, runtime_ticks, synced_at) VALUES (5, 'v5', 'video', 1, 'Loose', 'loose', "
               "'/videos/Loose.mp4', 43, 'Loose.mp4', 0, 600000000, 'fixture')")
        channel = ChannelDraft(name="Course", orderMode=OrderMode.custom,
                               entries=[ChannelEntry(kind=EntryKind.videoGroup, refID=42)])
        channel.number = 9
        channel_id = ChannelStore(db).create(channel, iso_now())
        collection = CollectionDraft(title="Lessons")
        collection.entries = [CollectionEntry(kind=EntryKind.videoGroup, refID=42)]
        collection_id = CollectionStore(db).create(collection, iso_now())
        db.transaction(lambda: VideoHierarchy.rebuild(db))
        self.assertEqual(db.query("SELECT ref_id FROM channel_entries WHERE channel_id = ?", channel_id)[0]
                         .int("ref_id"), 42)
        self.assertEqual(CollectionStore(db).draft(collection_id).entries[0].refID, 42)
        sub = db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'")[0].int("id")
        index = RuleIndex.load(db)
        expand = ProgramList.expand
        self.assertEqual([c.item_id for c in expand([ChannelEntry(kind=EntryKind.videoGroup, refID=sub)], db)], [2, 3])
        self.assertEqual([c.item_id for c in expand([ChannelEntry(kind=EntryKind.videoGroup, refID=42)], db)],
                         [1, 2, 3, 4])
        selected = CollectionDraft(title="Subfolder")
        selected.entries = [CollectionEntry(kind=EntryKind.videoGroup, refID=sub),
                            CollectionEntry(kind=EntryKind.videoGroup, refID=42)]
        self.assertEqual(set(CollectionStore(db).play(selected, index=index).item_ids), {1, 2, 3, 4})
        ChannelStore(db).create(ChannelDraft(name="Part", number=10,
                                             entries=[ChannelEntry(kind=EntryKind.videoGroup, refID=sub)]), iso_now())
        self.assertEqual(ChannelStore(db).channels_using(EntryKind.videoGroup, sub), ["10 Part"])

    def test_fixture_groups_play_their_direct_members(self) -> None:
        from support_channels import fixture_database
        db = fixture_database()
        expand = ProgramList.expand
        self.assertEqual([c.item_id for c in expand([ChannelEntry(kind=EntryKind.videoGroup, refID=1)], db)],
                         [30, 31, 32])
        self.assertEqual([c.item_id for c in expand([ChannelEntry(kind=EntryKind.videoGroup, refID=2)], db)], [30])
        # The too-short video in the root group is left out.
        self.assertEqual([c.item_id for c in expand([ChannelEntry(kind=EntryKind.videoGroup, refID=3)], db)], [33])


class ArtworkChannelLogoTests(unittest.TestCase):
    """The channel-logo half of `HardeningTests.artworkMutationsRemoveOnlyUnreferencedFilesAndBackupsKeepTheirCopy`
    (the collection-image half belongs to the collection routes)."""

    def test_logo_mutations_remove_only_unreferenced_files_and_backups_keep_their_copy(self) -> None:
        from primetime.app import AppServices
        from primetime.operations.backup import Backups
        from support import scratch
        root = scratch(self)
        db = test_database()
        channel = db.transaction(lambda: ChannelStore(db).create(ChannelDraft(name="Artwork"), iso_now()))
        services = AppServices(db=db, config_directory=root, playout=PlayoutService(db))
        server = RunningServer(self, channel_router(services))
        png = bytes([137, 80, 78, 71])
        route = f"/api/channels/{channel}/logo"

        def current() -> str:
            return db.query("SELECT logo_file AS file FROM channels WHERE id = ?", channel)[0].string("file")

        previous = None
        for _ in range(2):
            self.assertEqual(server.request("PUT", route, png, {"Content-Type": "image/png"}).status, 200)
            if previous is not None:
                self.assertFalse(os.path.exists(os.path.join(root, "logos", previous)))
            previous = current()
        archive = swiftjson.loads(Backups.export(db, root))
        self.assertEqual(server.request("DELETE", route).status, 200)
        self.assertFalse(os.path.exists(os.path.join(root, "logos", previous)))
        self.assertTrue(any(entry["path"] == f"logos/{previous}" for entry in archive["files"]))
        self.assertEqual(server.request("PUT", route, png, {"Content-Type": "image/png"}).status, 200)
        file = current()
        self.assertIn(server.request("DELETE", f"/api/channels/{channel}").status, (200, 204))
        self.assertFalse(os.path.exists(os.path.join(root, "logos", file)))
        outside = os.path.join(root, "keep.png")
        with open(outside, "wb") as handle:
            handle.write(b"\x01")
        from primetime.channels.channel_routes import _artwork
        _artwork().remove("../keep.png", "logos", root, db)
        self.assertTrue(os.path.exists(outside))


if __name__ == "__main__":
    unittest.main()
