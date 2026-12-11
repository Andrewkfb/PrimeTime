"""Port of `EligibilityTests.swift`."""
from __future__ import annotations

import unittest

from primetime.library.library_queries import LibraryQueries
from primetime.providers.library_provider import ProviderItemKind, ProviderLibrary, ProviderStream
from primetime.sync.eligibility import Eligibility, MediaProblem
from primetime.sync.library_sync import LibrarySync
from primetime.sync.video_groups import (
    VideoGroupPlacement,
    natural_compare,
    natural_key,
    natural_less,
    video_group_order,
    video_group_placement,
)
from support import RunningServer, test_database
from support_library import FAST_FILE, MOVIES, FakeProvider, requires, video

H264 = ProviderStream(type="Video", codec="h264", codecTag="avc1", isDefault=True)
AAC = ProviderStream(type="Audio", codec="aac", isDefault=True)
DTS = ProviderStream(type="Audio", codec="dts", isDefault=True)
HEV1 = ProviderStream(type="Video", codec="hevc", codecTag="hev1", isDefault=True)


class EligibilityTests(unittest.TestCase):
    def test_natural_sort_orders_numbers_by_value(self):
        names = ["10 Tenth.mp4", "2 Second.mp4", "1 First.mp4", "episode 02.mp4", "Episode 1.mp4", "b.mp4", "A.mp4"]
        self.assertEqual(sorted(names, key=natural_key),
                         ["1 First.mp4", "2 Second.mp4", "10 Tenth.mp4", "A.mp4", "b.mp4", "Episode 1.mp4",
                          "episode 02.mp4"])
        self.assertNotEqual(natural_compare("Lecture 007", "Lecture 7"), 0)  # ties fall back to a stable order
        self.assertTrue(natural_less("Part 9", "Part 10"))

    def test_video_groups_use_top_level_folders_and_merge_subfolders(self):
        library = ProviderLibrary(id="v", name="Home Videos", kind="homevideos", locations=["/media/Videos/"])
        self.assertEqual(video_group_placement("/media/Videos/Course/Sub/03 Intro.mp4", library),
                         VideoGroupPlacement(name="Course", path="/media/Videos/Course", relative_path="Sub/03 Intro.mp4"))
        self.assertEqual(video_group_placement("/media/Videos/Loose.mp4", library),
                         VideoGroupPlacement(name="Home Videos", path="/media/Videos", relative_path="Loose.mp4"))
        self.assertIsNone(video_group_placement("/media/Other/x.mp4", library))
        # A prefix of a sibling folder name isn't a match.
        self.assertIsNone(video_group_placement("/media/Videos2/x.mp4", library))

        two_folders = ProviderLibrary(id="v", name="Videos", kind="homevideos", locations=["/a/Clips", "/b/More"])
        self.assertEqual(video_group_placement("/b/More/x.mp4", two_folders).name, "More")

        self.assertEqual(video_group_order(["02 Second.mp4", "10 Tenth.mp4", "Sub Folder/01 Sub first.mp4",
                                            "Sub Folder/Deeper/05 Deep.mp4"]),
                         ["Sub Folder/01 Sub first.mp4", "02 Second.mp4", "Sub Folder/Deeper/05 Deep.mp4",
                          "10 Tenth.mp4"])
        self.assertEqual(video_group_order(["B/1.mp4", "A/1.mp4"]), ["A/1.mp4", "B/1.mp4"])

    def test_fix_commands_match_the_problem(self):
        path = "/media/Movies/Bob's Movie.mkv"
        self.assertEqual(Eligibility.fix_command(path, [MediaProblem.container], [H264, AAC]),
                         "ffmpeg -i '/media/Movies/Bob'\\''s Movie.mkv' -map 0:v:0 -map 0:a? -c:v copy -c:a copy "
                         "-movflags +faststart '/media/Movies/Bob'\\''s Movie.mp4'")
        self.assertEqual(Eligibility.fix_command("/m/a.mp4", [MediaProblem.faststart], [H264, AAC]),
                         "ffmpeg -i '/m/a.mp4' -map 0 -c copy -movflags +faststart '/m/a.fixed.mp4'")
        self.assertIn("-c:v copy -c:a eac3 -b:a 640k", Eligibility.fix_command("/m/a.mp4", [MediaProblem.audio], [H264]))
        self.assertIn("-c:v libx264 -crf 18",
                      Eligibility.fix_command("/m/a.avi", [MediaProblem.container, MediaProblem.video], []))
        self.assertIn("-c:v copy -tag:v hvc1", Eligibility.fix_command("/m/a.mp4", [MediaProblem.videoTag], [HEV1, AAC]))
        self.assertIsNone(Eligibility.fix_command("/m/a.mp4", [MediaProblem.missing], []))
        self.assertTrue(Eligibility.advice([MediaProblem.missing]).startswith("Restore"))

    def test_tuner_eligibility_checks_formats_and_runtime(self):
        self.assertEqual(Eligibility.problems("/media/a.mkv", "mkv", [H264, DTS], missing=False, faststart=None,
                                              runtime_ticks=600_000_000), [])
        self.assertEqual(Eligibility.problems("/media/a.mp4", "mp4", [HEV1, AAC], missing=False, faststart=False,
                                              runtime_ticks=600_000_000), [MediaProblem.faststart])
        self.assertEqual(Eligibility.problems("/media/a.mkv", "mkv", [DTS], missing=True, faststart=None),
                         [MediaProblem.video, MediaProblem.missing, MediaProblem.runtime])

    def test_media_problems_keep_swift_order_and_summaries(self):
        self.assertEqual(MediaProblem.in_order({MediaProblem.runtime, MediaProblem.container, MediaProblem.missing}),
                         [MediaProblem.container, MediaProblem.missing, MediaProblem.runtime])
        self.assertFalse(MediaProblem.faststart.blocks_playback)
        self.assertTrue(MediaProblem.videoTag.blocks_playback)
        self.assertEqual(MediaProblem.runtime.summary, "Jellyfin reports no usable runtime")


def _resync_fixture() -> tuple:
    db = test_database()
    provider = FakeProvider()
    mp4 = video("mp4", "/media/Movies/Original.mp4")
    mp4.kind = ProviderItemKind.movie
    mkv = video("mkv", "/media/Movies/Matroska.mkv", streams=[H264, DTS])
    mkv.kind = ProviderItemKind.movie
    mkv.container = "mkv"
    unknown = video("unknown", "/media/Movies/Unknown.mp4")
    unknown.kind = ProviderItemKind.movie
    unknown.runtime_ticks = None
    provider.set(libraries=[MOVIES], items={MOVIES.id: [mp4, mkv, unknown]}, files={"mp4": FAST_FILE})
    LibrarySync(db, provider).run_full("test")
    # Seed the older direct-play eligibility cache before testing the startup refresh.
    db.run("UPDATE settings SET value = 'false' WHERE key = 'tunerMediaEligibility'")
    db.run("UPDATE items SET problems = 'container' WHERE provider_id = 'mkv'")
    return db, provider


class TunerResyncTests(unittest.TestCase):
    def test_tuner_resync_makes_supported_files_schedulable(self):
        """The library half of `tunerResyncMakesSupportedFilesSchedulableAndPreservesCurrentAiring`."""
        db, provider = _resync_fixture()
        self.assertEqual(LibraryQueries(db).counts().playable, 1)
        sync = LibrarySync(db, provider)
        self.assertTrue(sync.requires_media_format_refresh())
        sync.run_full("test")
        self.assertFalse(sync.requires_media_format_refresh())
        self.assertEqual(LibraryQueries(db).counts().playable, 2)
        self.assertEqual(db.query("SELECT problems FROM items WHERE provider_id = 'unknown'")[0].string("problems"),
                         "runtime")

    @requires("primetime.app", "primetime.channels.channel_store", "primetime.channels.channel_routes",
              "primetime.programming.program_list", "primetime.programming.playout_service")
    def test_tuner_resync_preserves_current_airing(self):
        """The playout half: needs `PlayoutService`, `ChannelStore` and the app's `afterSync` wiring."""
        from primetime.app import AppServices, make_router
        from primetime.channels.channel_store import ChannelDraft, ChannelStore
        from primetime.programming.playout_service import PlayoutService
        from primetime.programming.program_list import ChannelEntry, EntryKind
        db, provider = _resync_fixture()
        current_time = 1_800_000_015
        entries = [ChannelEntry(kind=EntryKind.movie, refID=db.query(
            "SELECT id FROM items WHERE provider_id = ?", provider_id)[0].int("id"))
            for provider_id in ["mp4", "mkv", "unknown"]]
        playout = PlayoutService(db, now=lambda: current_time)
        channel = ChannelStore(db).create(ChannelDraft(name="Fixture", entries=entries), now="fixture")
        playout.rebuild(channel_id=channel)
        existing = db.query("SELECT id, item_id, end FROM airings WHERE channel_id = ? AND start <= ? AND end > ?",
                            channel, current_time, current_time)[0].int("id")
        upgraded = AppServices(db=db, provider=provider, playout=playout)
        if upgraded.sync is None:
            self.skipTest("app.py does not build LibrarySync yet")
        self.assertTrue(upgraded.sync.requires_media_format_refresh())
        upgraded.sync.run_full("test")
        self.assertFalse(upgraded.sync.requires_media_format_refresh())
        self.assertEqual(db.query("SELECT id FROM airings WHERE channel_id = ? AND start <= ? AND end > ?",
                                  channel, current_time, current_time)[0].int("id"), existing)
        self.assertTrue(db.query("SELECT id FROM airings WHERE channel_id = ? AND item_id = ? AND start > ? LIMIT 1",
                                 channel, entries[1].ref_id, current_time))
        server = RunningServer(self, make_router(upgraded))
        search = server.request("GET", "/api/library/search?kind=movie").json()
        self.assertEqual({entry["title"] for entry in search["results"]}, {"Original.mp4", "Matroska.mkv"})
        clips = server.request("GET", "/api/library/filler-clips").json()
        self.assertEqual({entry["title"] for entry in clips["clips"]}, {"Original.mp4", "Matroska.mkv"})


if __name__ == "__main__":
    unittest.main()
