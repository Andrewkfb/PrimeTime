"""Port of `SyncTests.swift` (the nightly-run case is in `test_server.py`)."""
from __future__ import annotations

import time
import unittest
from dataclasses import dataclass

from primetime import swiftjson
from primetime.configuration import JellyfinConfiguration
from primetime.library.library_queries import LibraryQueries
from primetime.providers.credential_store import PersonalAccount
from primetime.providers.jellyfin_client import JellyfinClient, JellyfinError, URLError
from primetime.providers.library_provider import ProviderItem, ProviderItemKind, ProviderLibrary, ProviderLibraryScan
from primetime.sync.faststart_probe import FaststartProbe
from primetime.sync.library_sync import LibrarySync, SyncStepError
from support import RunningServer, test_database
from support_library import (
    FAST_FILE,
    MOVIES,
    SHOWS,
    SLOW_FILE,
    VIDEOS,
    FakeProvider,
    library_router,
    library_services,
    mp4,
    query_items,
    requires,
    result,
    sample_library,
    url_path,
    video,
)


def personal(url: str = "http://fixture", key: str = "fixture") -> JellyfinConfiguration:
    return JellyfinConfiguration(url, key, personal_account=PersonalAccount(user_id="personal-user"))


def scalar(db, sql: str, column: str, *values):
    rows = db.query(sql, *values)
    return rows[0][column] if rows else None


class SyncTests(unittest.TestCase):
    def test_full_sync_defers_while_jellyfin_scans_or_when_a_scan_finishes_during_the_read(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        first_success = sync.status.lastSuccessAt
        self.assertIsNotNone(first_success)
        initial = ProviderLibraryScan(active=False, last_finished_at="first")
        running = ProviderLibraryScan(active=True, last_finished_at="first")
        finished = ProviderLibraryScan(active=False, last_finished_at="second")
        provider.remove("m2")

        for scans in [[running], [initial, running], [initial, finished]]:
            provider.set_scans(scans)
            sync.run_full("schedule")
            self.assertTrue(sync.status.waitingForScan)
            self.assertEqual(sync.status.lastSuccessAt, first_success)
            self.assertEqual(db.query("SELECT missing FROM items WHERE provider_id = 'm2'")[0].bool("missing"), False)
            self.assertEqual(scalar(db, "SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1", "status"), "deferred")
        self.assertTrue(LibrarySync(db, provider).status.waitingForScan)

        provider.set_scans([finished, finished])
        sync.run_full("manual")
        self.assertFalse(sync.status.waitingForScan)
        self.assertEqual(db.query("SELECT missing FROM items WHERE provider_id = 'm2'")[0].bool("missing"), True)
        sync.shutdown()

    def test_a_deferred_full_sync_retries_after_the_scan(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        finished = ProviderLibraryScan(active=False, last_finished_at="finished")
        provider.set_scans([ProviderLibraryScan(active=True), finished, finished])
        sync = LibrarySync(db, provider, scan_retry_delay=0.02)
        sync.run_full("schedule")
        deadline = time.monotonic() + 5
        while sync.status.lastSuccessAt is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(sync.status.lastSuccessAt)
        self.assertFalse(sync.status.waitingForScan)
        self.assertEqual([row.string("status") for row in db.query("SELECT status FROM sync_runs ORDER BY id")],
                         ["deferred", "ok"])
        sync.shutdown()

    def test_jellyfin_library_scan_uses_the_global_scan_task(self):
        configuration = JellyfinConfiguration("http://fixture/jellyfin", "fixture")

        def transport(request):
            self.assertEqual(url_path(request), "/jellyfin/ScheduledTasks")
            return result(200, '[{"Key":"Other","State":"Idle"},{"Key":"RefreshLibrary","State":"Cancelling",'
                               '"LastExecutionResult":{"EndTimeUtc":"2026-12-02T00:00:00Z"}}]')

        client = JellyfinClient(configuration, transport)
        self.assertEqual(client.library_scan(),
                         ProviderLibraryScan(active=True, last_finished_at="2026-12-02T00:00:00Z"))
        unavailable = JellyfinClient(configuration, lambda _: result(403))
        self.assertIsNone(unavailable.library_scan())

    def test_series_details_warn_only_when_episode_paths_suggest_separate_season_trees(self):
        db = test_database()
        provider = FakeProvider()
        path = "/media/Shows/Netflix"
        series = ProviderItem(id="category", kind=ProviderItemKind.series, title="Netflix Presents: The Characters",
                              path=path)
        first = video("first", path + "/One/Season 01/Episode.mp4")
        first.kind = ProviderItemKind.episode
        first.series_id = series.id
        second = video("second", path + "/Two/S01/Episode.mp4")
        second.kind = ProviderItemKind.episode
        second.series_id = series.id
        provider.set(libraries=[SHOWS], items={SHOWS.id: [series, first, second]})
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        series_id = db.query("SELECT id FROM items WHERE provider_id = 'category'")[0].int("id")
        queries = LibraryQueries(db)
        self.assertTrue(queries.item(series_id, provider).possibleSeriesFolderMismatch)

        first.path = path + "/Season 01/Episode.mp4"
        second.path = path + "/Season 02/Episode.mp4"
        provider.set(libraries=[SHOWS], items={SHOWS.id: [series, first, second]})
        sync.run_full("test")
        self.assertIsNone(queries.item(series_id, provider).possibleSeriesFolderMismatch)

    def test_full_sync_caches_library_groups_collections_and_flags(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        status = sync.status
        self.assertEqual(status.state, "idle", status.error)
        summary = status.summary
        self.assertEqual((summary.movies, summary.series, summary.episodes, summary.videos), (2, 1, 1, 4))
        self.assertEqual((summary.videoGroups, summary.collections), (3, 1))
        self.assertEqual((summary.flagged, summary.slow), (1, 1))
        self.assertEqual(summary.probed, 6)  # the AVI is not probed
        self.assertEqual(scalar(db, "SELECT COUNT(*) AS n FROM libraries", "n"), 3)  # music is skipped

        episode = db.query("SELECT * FROM items WHERE provider_id = 'e1'")[0]
        series_id = scalar(db, "SELECT id FROM items WHERE provider_id = 's1'", "id")
        self.assertEqual(episode.int("series_id"), series_id)
        self.assertIsNotNone(episode.int("season_id"))
        self.assertEqual(scalar(db, "SELECT problems FROM items WHERE provider_id = 'm1'", "problems"), "faststart")
        self.assertEqual(scalar(db, "SELECT problems FROM items WHERE provider_id = 'm2'", "problems"), "container")

        order = [f"{row.string('name')}:{row.string('provider_id')}" for row in db.query("""
            SELECT i.provider_id, g.name FROM items i JOIN video_groups g ON g.id = i.video_group_id
            ORDER BY g.name, i.group_order
            """)]
        self.assertEqual(order, ["Course:v1", "Course:v2", "Course:v10", "Videos:vr"])
        members = db.query("SELECT i.provider_id FROM provider_collection_items c JOIN items i ON i.id = c.item_id "
                           "ORDER BY position")
        self.assertEqual([row.string("provider_id") for row in members], ["m1", "s1"])

        # A second sync re-probes nothing.
        reads = provider.range_reads
        sync.run_full("test")
        self.assertEqual(provider.range_reads, reads)
        self.assertEqual(sync.status.summary.probed, 0)

    def test_stored_json_matches_swift_sorted_keys(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        LibrarySync(db, provider).run_full("test")
        row = db.query("SELECT streams, people, genres, provider_ids FROM items WHERE provider_id = 'm1'")[0]
        self.assertEqual(row.string("streams"),
                         '[{"codec":"h264","isDefault":true,"type":"Video"},{"codec":"aac","isDefault":true,"type":"Audio"}]')
        self.assertEqual((row.string("people"), row.string("genres"), row.string("provider_ids")),
                         ("[]", '["Crime","Drama"]', "{}"))
        self.assertEqual(scalar(db, "SELECT locations FROM libraries WHERE provider_id = 'lib-movies'", "locations"),
                         '["\\/media\\/Movies"]')
        summary = swiftjson.loads(scalar(db, "SELECT summary FROM sync_runs ORDER BY id DESC LIMIT 1", "summary"))
        self.assertEqual(list(summary), ["movies", "series", "episodes", "videos", "videoGroups", "collections",
                                         "relinked", "missing", "flagged", "slow", "probed", "probeFailures"])

    def test_resync_relinks_changed_ids_and_marks_missing(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        ids_before = {row.string("path"): row.int("id") for row in db.query("SELECT id, path FROM items")}

        # The library was re-created (same paths, new IDs), one video moved folders, and one vanished.
        movie = video("m1-new", "/media/Movies/Heat (1995).mp4", size=len(SLOW_FILE))
        movie.kind = ProviderItemKind.movie
        moved = video("v2-new", "/media/Videos/Elsewhere/2 Two.mp4")
        moved.file_size = len(FAST_FILE)
        provider.set(libraries=[MOVIES, VIDEOS],
                     items={"lib-movies": [movie], "lib-videos": [video("v10", "/media/Videos/Course/10 Ten.mp4"), moved]},
                     files={"m1-new": SLOW_FILE, "v2-new": FAST_FILE})
        sync.run_full("test")
        status = sync.status
        self.assertEqual(status.state, "idle", status.error or "")
        self.assertEqual(status.summary.relinked, 2)
        self.assertEqual(scalar(db, "SELECT id FROM items WHERE provider_id = 'm1-new'", "id"),
                         ids_before["/media/Movies/Heat (1995).mp4"])
        self.assertEqual(scalar(db, "SELECT id FROM items WHERE provider_id = 'v2-new'", "id"),
                         ids_before["/media/Videos/Course/2 Two.mp4"])
        # The relinked movie kept its faststart result, so it isn't probed again.
        self.assertEqual(db.query("SELECT faststart FROM items WHERE provider_id = 'm1-new'")[0].bool("faststart"),
                         False)

        missing = db.query("SELECT provider_id, problems FROM items WHERE missing = 1 ORDER BY provider_id")
        self.assertEqual([row.string("provider_id") for row in missing], ["e1", "m2", "s1", "se1", "v1", "vr"])
        problems = {row.string("provider_id"): row.string("problems") for row in missing}
        self.assertEqual(problems["e1"], "missing")
        self.assertEqual(problems["s1"], "")  # not a playable item
        self.assertEqual(db.query("SELECT missing FROM libraries WHERE provider_id = 'lib-shows'")[0].bool("missing"),
                         True)
        self.assertEqual(db.query("SELECT missing FROM provider_collections")[0].bool("missing"), True)
        groups = [f"{row.string('name')}={row.int('missing')}"
                  for row in db.query("SELECT name, missing FROM video_groups ORDER BY name")]
        self.assertEqual(groups, ["Course=0", "Elsewhere=0", "Extras=1", "Videos=1"])

    def test_replaced_file_is_probed_again(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        # Heat was fixed with faststart: same ID and path, new size.
        fixed = mp4([("ftyp", 24), ("moov", 56), ("mdat", 64)])
        movie = video("m1", "/media/Movies/Heat (1995).mp4", size=len(fixed))
        movie.kind = ProviderItemKind.movie
        provider.set(libraries=[MOVIES], items={"lib-movies": [movie]}, files={"m1": fixed})
        sync.run_full("test")
        row = db.query("SELECT faststart, problems FROM items WHERE provider_id = 'm1'")[0]
        self.assertEqual(row.bool("faststart"), True)
        self.assertEqual(row.string("problems"), "")

    def test_webhook_batch_syncs_only_changed_items(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")

        items = [video("v10", "/media/Videos/Course/10 Ten.mp4"), video("v2", "/media/Videos/Course/2 Two.mp4"),
                 video("v1", "/media/Videos/Course/Extras/1 One.mp4"), video("vr", "/media/Videos/Root.mp4"),
                 video("v3", "/media/Videos/Course/3 Three.mp4")]
        items[0].user_data.played = True
        provider.set(libraries=[MOVIES, SHOWS, VIDEOS],
                     items={"lib-movies": provider.items_in(MOVIES), "lib-shows": provider.items_in(SHOWS),
                            "lib-videos": items},
                     files={"v3": FAST_FILE})
        sync.enqueue_changes(changed=["v3", "v10"], removed=["vr"], delay=0.01)
        sync.enqueue_changes(changed=["v3"], removed=[], delay=0.01)
        time.sleep(0.1)
        sync.flush_changes()

        self.assertEqual(sync.status.trigger, "webhook")
        self.assertEqual(db.query("SELECT played FROM items WHERE provider_id = 'v10'")[0].bool("played"), True)
        self.assertEqual(db.query("SELECT missing FROM items WHERE provider_id = 'vr'")[0].bool("missing"), True)
        order = db.query("SELECT provider_id FROM items WHERE video_group_id IS NOT NULL AND missing = 0 "
                         "ORDER BY video_group_id, group_order")
        self.assertEqual([row.string("provider_id") for row in order], ["v1", "v2", "v3", "v10"])
        self.assertEqual(db.query("SELECT faststart FROM items WHERE provider_id = 'v3'")[0].bool("faststart"), True)

    def test_webhook_episode_for_unknown_series_falls_back_to_full_sync(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        series = ProviderItem(id="s2", kind=ProviderItemKind.series, title="Dark", path="/media/Shows/Dark")
        episode = video("e2", "/media/Shows/Dark/S01/Dark S01E01.mp4")
        episode.kind = ProviderItemKind.episode
        episode.series_id = "s2"
        provider.set(libraries=[MOVIES, SHOWS, VIDEOS],
                     items={"lib-shows": [series, episode], "lib-movies": provider.items_in(MOVIES),
                            "lib-videos": provider.items_in(VIDEOS)}, files={"e2": FAST_FILE})
        sync.enqueue_changes(changed=["e2"], removed=[], delay=0.001)
        sync.flush_changes()
        row = db.query("SELECT series_id FROM items WHERE provider_id = 'e2'")[0]
        self.assertEqual(row.int("series_id"), scalar(db, "SELECT id FROM items WHERE provider_id = 's2'", "id"))
        self.assertEqual(scalar(db, "SELECT trigger FROM sync_runs ORDER BY id DESC LIMIT 1", "trigger"), "webhook")

    def test_faststart_probe_walks_top_level_boxes(self):
        provider = FakeProvider()
        large = (1).to_bytes(4, "big") + b"free" + (32).to_bytes(8, "big") + bytes(16)
        provider.set(libraries=[], items={}, files={
            "fast": FAST_FILE, "slow": SLOW_FILE, "large": mp4([("ftyp", 16)]) + large + mp4([("moov", 16)]),
            "short": bytes([0, 0, 0]), "neither": mp4([("ftyp", 16), ("free", 16)]),
        })
        self.assertEqual(FaststartProbe.probe("fast", provider),
                         FaststartProbe.Result(faststart=True, file_size=len(FAST_FILE)))
        self.assertIs(FaststartProbe.probe("slow", provider).faststart, False)
        self.assertIs(FaststartProbe.probe("large", provider).faststart, True)
        self.assertIsNone(FaststartProbe.probe("short", provider).faststart)
        self.assertIsNone(FaststartProbe.probe("neither", provider).faststart)
        with self.assertRaises(JellyfinError):
            FaststartProbe.probe("absent", provider)

    def test_empty_full_sync_preserves_cache_and_does_not_refresh_playout(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        before = db.query("SELECT * FROM items")
        stamp = before[0].string("synced_at")
        for libraries in [[], [MOVIES]]:
            provider.set(libraries=libraries, items={})
            sync.run_full("test")
            self.assertEqual(sync.status.state, "failed")
            self.assertEqual(db.query("SELECT id FROM items WHERE missing = 1"), [])
            self.assertEqual(db.query("SELECT id FROM libraries WHERE missing = 1"), [])
            self.assertTrue(all(row.string("synced_at") == stamp for row in db.query("SELECT synced_at FROM items")))
        sample_library(provider)
        sync.run_full("test")
        self.assertEqual(sync.status.state, "idle")

    def test_user_data_sync_preserves_structure_and_skips_file_probes(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        reads = provider.range_reads
        movie = video("m1", "/incorrect/metadata.mp4")
        movie.kind = ProviderItemKind.movie
        movie.title = "Must not replace metadata"
        movie.user_data.played = True
        movie.user_data.favorite = True
        movie.user_data.position_ticks = 123
        # Empty libraries/collections would destroy the cache on the structural path.
        provider.set(libraries=[], items={"lib-movies": [movie]})
        sync.enqueue_changes(changed=["m1"], removed=[], user_data_only=True)
        sync.flush_changes()
        self.assertEqual(sync.status.state, "idle")
        row = db.query("SELECT * FROM items WHERE provider_id = 'm1'")[0]
        self.assertEqual(row.string("title"), "Heat")
        self.assertTrue(row.bool("played") and row.bool("favorite"))
        self.assertEqual(row.int("position_ticks"), 123)
        self.assertIsNotNone(row.string("favorited_at"))
        self.assertEqual(len(db.query("SELECT id FROM provider_collections WHERE missing = 0")), 1)
        self.assertEqual(provider.range_reads, reads)

    def test_structural_video_sync_leaves_untouched_roots_alone_and_retires_moved_root(self):
        db = test_database()
        provider = FakeProvider()
        sample_library(provider)
        sync = LibrarySync(db, provider)
        sync.run_full("test")
        untouched = scalar(db, "SELECT video_group_id FROM items WHERE provider_id = 'vr'", "video_group_id")
        self.assertIsNotNone(untouched)
        db.execute(f"""
            CREATE TRIGGER protect_untouched_root BEFORE UPDATE ON video_groups
            WHEN OLD.id = {untouched} BEGIN SELECT RAISE(ABORT, 'Untouched root rebuilt'); END;
            """)
        provider.set(libraries=[VIDEOS], items={VIDEOS.id: [video("v2", "/media/Videos/Course/2 Two.mp4")]})
        sync.enqueue_changes(changed=["v2"], removed=[], delay=0)
        sync.flush_changes()
        self.assertEqual(sync.status.state, "idle", sync.status.error)
        # Move every remaining Course item into another root. The old root and its child must retire.
        moved = [video("v2", "/media/Videos/New/2 Two.mp4"), video("v1", "/media/Videos/New/1 One.mp4"),
                 video("v10", "/media/Videos/New/10 Ten.mp4")]
        provider.set(libraries=[VIDEOS], items={VIDEOS.id: moved})
        sync.enqueue_changes(changed=[item.id for item in moved], removed=[], delay=0)
        sync.flush_changes()
        self.assertEqual(sync.status.state, "idle", sync.status.error)
        self.assertEqual(db.query("SELECT name FROM video_groups WHERE name IN ('Course', 'Extras') AND missing = 0"),
                         [])

    def test_targeted_user_data_includes_jellyfin_folder_favorites_without_structural_fetches(self):
        db = test_database()
        db.run("INSERT INTO libraries (id, provider_id, name, locations) VALUES (1, 'videos', 'Videos', '[]')")
        db.run("INSERT INTO video_groups (library_id, name, path, provider_id) VALUES (1, 'Course', '/videos/Course', "
               "'folder')")

        def transport(request):
            self.assertEqual(url_path(request), "/Items")
            query = query_items(request)
            self.assertIn(("ids", "folder"), query)
            self.assertIn(("fields", ""), query)
            return result(200, '{"Items":[{"Id":"folder","Name":"Course","Type":"Folder","UserData":{"IsFavorite":true}}],'
                               '"TotalRecordCount":1}')

        sync = LibrarySync(db, JellyfinClient(personal(), transport))
        sync.enqueue_changes(changed=["folder"], removed=[], user_data_only=True)
        sync.flush_changes()
        self.assertEqual(sync.status.state, "idle")
        self.assertEqual(db.query("SELECT favorite FROM video_groups WHERE provider_id = 'folder'")[0].bool("favorite"),
                         True)

    def test_full_sync_failure_names_the_library_and_reason_without_leaking_details(self):
        db = test_database()

        def transport(request):
            parent = dict(query_items(request)).get("parentId")
            path = url_path(request)
            if path == "/Library/VirtualFolders":
                return result(200, '[{"ItemId":"m","Name":"Movies","CollectionType":"movies"},'
                                   '{"ItemId":"t","Name":"TV Shows","CollectionType":"tvshows"}]')
            if path == "/Items" and parent == "m":
                return result(200, '{"Items":[{"Id":"1","Name":"Film","Type":"Movie","Path":"/m/Film.mp4"}],'
                                   '"TotalRecordCount":1}')
            raise URLError(URLError.timed_out)

        sync = LibrarySync(db, JellyfinClient(personal(key="fixture-secret"), transport))
        sync.run_full("manual")
        status = sync.status
        self.assertEqual(status.state, "failed")
        self.assertEqual(status.error, "Reading “TV Shows” failed: Jellyfin took too long to respond.")
        self.assertNotIn("fixture-secret", status.error)

    def test_decoding_failures_report_only_the_field_path(self):
        data = b'{"Items":[{"Name":"ok"},{"Name":"/private/path"},{"Name":42}]}'
        with self.assertRaises(swiftjson.DecodeError) as caught:
            swiftjson.decode(_Page, swiftjson.loads(data))
        message = SyncStepError.describe(SyncStepError("Reading “TV”", caught.exception))
        self.assertEqual(message, "Reading “TV” failed: Jellyfin sent an item PrimeTime couldn't read "
                                  "(at .Items[2].Name).")

    def test_slow_library_pages_are_retried_smaller_instead_of_failing_the_sync(self):
        limits: list[int] = []

        def transport(request):
            query = dict(query_items(request))
            limit, start = int(query.get("limit", "0")), int(query.get("startIndex", "0"))
            limits.append(limit)
            # Jellyfin can only build up to 12 items in time.
            if limit > 12:
                raise URLError(URLError.timed_out)
            total = 30
            items = ",".join(f'{{"Id":"m{n}","Name":"Film {n}","Type":"Movie"}}' for n in range(start, min(start + limit, total)))
            return result(200, f'{{"Items":[{items}],"TotalRecordCount":{total}}}')

        provider = JellyfinClient(personal(), transport)
        items = provider.items_in(ProviderLibrary(id="m", name="Movies", kind="movies", locations=[]))
        self.assertEqual([item.id for item in items], [f"m{n}" for n in range(30)])
        self.assertEqual(limits[:4], [50, 25, 12, 12])

    def test_library_pages_that_time_out_at_the_smallest_size_still_fail(self):
        def transport(_):
            raise URLError(URLError.timed_out)

        provider = JellyfinClient(personal(), transport)
        with self.assertRaises(URLError):
            provider.items_in(ProviderLibrary(id="m", name="Movies", kind="movies", locations=[]))

    def test_items_without_names_get_stand_in_titles_instead_of_failing_the_sync(self):
        body = """
        {"Items":[
          {"Id":"s1","Name":"Show","Type":"Series","Path":"/tv/Show"},
          {"Id":"se1","Type":"Season","SeriesId":"s1","IndexNumber":1},
          {"Id":"e1","Name":null,"Type":"Episode","SeriesId":"s1","SeasonId":"se1","IndexNumber":3,"ParentIndexNumber":1,
           "Path":"/tv/Show/Season 1/Show - S01E03.mp4","People":[{"Name":null,"Type":"Actor"},{"Name":"Ann","Type":"Actor"}],
           "Studios":[{"Name":null},{"Name":"Net"}]},
          {"Id":"e2","Name":"  ","Type":"Episode","SeriesId":"s1","SeasonId":"se1","Path":"/tv/Show/Season 1/Extra Bit.mkv"},
          {"Id":"se0","Type":"Season","SeriesId":"s1","IndexNumber":0}
        ],"TotalRecordCount":5}
        """
        provider = JellyfinClient(personal(), lambda _: result(200, body))
        items = provider.items_in(ProviderLibrary(id="tv", name="Shows", kind="tvshows", locations=[]))
        self.assertEqual([item.title for item in items], ["Show", "Season 1", "Episode 3", "Extra Bit", "Specials"])
        self.assertEqual([person.name for person in items[2].people], ["Ann"])
        self.assertEqual(items[2].studios, ["Net"])


@dataclass
class _Item:
    Name: str


@dataclass
class _Page:
    Items: list[_Item]


class LibraryRouteTests(unittest.TestCase):
    """`libraryRoutesServeTheCache`, split so the parts that need the channels area can wait for it."""

    def setUp(self):
        self.db = test_database()
        self.provider = FakeProvider()
        sample_library(self.provider)
        self.services = library_services(self.db, self.provider, webhook_secret="hook-secret")
        self.services.sync.run_full("test")
        self.server = RunningServer(self, library_router(self.services))

    def test_library_routes_serve_the_cache(self):
        server = self.server
        overview = server.request("GET", "/api/library").json()
        counts = overview["counts"]
        self.assertEqual((counts["movies"], counts["flagged"], counts["slow"]), (2, 1, 1))
        self.assertEqual(counts["playable"], 6)
        self.assertEqual(overview["genres"], ["Crime", "Drama"])
        self.assertTrue(overview["sync"]["lastSuccessAt"].endswith("Z"))

        page = server.request("GET", "/api/library/items?tab=movies&genre=Crime").json()
        self.assertEqual([entry["title"] for entry in page["entries"]], ["Heat"])
        self.assertEqual(page["entries"][0]["status"], "slow")
        page = server.request("GET", "/api/library/items?tab=movies&q=%25").json()
        self.assertEqual(page["total"], 0)  # % is a literal, not a wildcard
        page = server.request("GET", "/api/library/items?tab=shows").json()
        self.assertEqual(page["entries"][0]["subtitle"], "1 episode")
        page = server.request("GET", "/api/library/items?tab=videos&q=One").json()
        self.assertEqual([entry["title"] for entry in page["entries"]], ["Course", "Extras"])
        self.assertEqual(page["entries"][0]["count"], 3)
        self.assertEqual(server.request("GET", "/api/library/items?tab=nope").status, 400)

        page = server.request("GET", "/api/library/items?tab=flagged").json()
        self.assertEqual({entry["title"] for entry in page["entries"]}, {"Heat", "Alien"})
        self.assertTrue(all(entry.get("fixCommand") is not None for entry in page["entries"]))
        flagged_id = next(entry["id"] for entry in page["entries"] if entry["title"] == "Alien")
        self.assertEqual(server.request("GET", "/api/library/items/999999").status, 404)
        image = server.request("GET", f"/api/images/items/{flagged_id}")
        self.assertEqual(image.status, 200)
        self.assertEqual(image.header("Content-Type"), "image/jpeg")
        self.assertEqual(image.header("Cache-Control"), "max-age=300")

        # Webhook: wrong secret, then a batch in the plugin's template format.
        self.assertEqual(server.request("POST", "/api/hooks/jellyfin", "{}",
                                        {"X-PrimeTime-Secret": "nope"}).status, 401)
        accepted = server.request("POST", "/api/hooks/jellyfin", '{"NotificationType":"ItemDeleted","ItemId":"VR"}',
                                  {"X-PrimeTime-Secret": "hook-secret"})
        self.assertEqual(accepted.status, 200)
        self.assertEqual(accepted.json(), {"accepted": 1})

        disabled = RunningServer(self, library_router(library_services(self.db, self.provider)))
        self.assertEqual(disabled.request("POST", "/api/hooks/jellyfin", "{}").status, 404)

    def test_sync_routes(self):
        self.assertEqual(self.server.request("GET", "/api/library/sync").json()["state"], "idle")
        self.assertEqual(self.server.request("POST", "/api/library/sync").status, 202)
        self.services.sync.flush_changes()  # waits for the queued run
        unconfigured = RunningServer(self, library_router(library_services(self.db, None)))
        self.assertEqual(unconfigured.request("POST", "/api/library/sync").status, 503)

    @requires("primetime.channels.channel_store", "primetime.programming.program_list")
    def test_item_and_group_details(self):
        server = self.server
        page = server.request("GET", "/api/library/items?tab=videos&q=One").json()
        group = server.request("GET", f"/api/library/groups/{page['entries'][0]['id']}").json()
        self.assertEqual([video["title"] for video in group["videos"]], ["1 One.mp4", "2 Two.mp4", "10 Ten.mp4"])
        self.assertEqual(group["subfolders"], ["Extras"])
        flagged = server.request("GET", "/api/library/items?tab=flagged").json()
        flagged_id = next(entry["id"] for entry in flagged["entries"] if entry["title"] == "Alien")
        item = server.request("GET", f"/api/library/items/{flagged_id}").json()
        self.assertEqual([problem["code"] for problem in item["problems"]], ["container"])
        self.assertEqual(item["providerURL"], "http://fake/web/#/details?id=m2")


if __name__ == "__main__":
    unittest.main()
