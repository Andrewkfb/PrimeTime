package com.andrewkfb.primetime.core

import kotlin.test.*
import kotlinx.coroutines.runBlocking

class PlaybackTests {
    private val t = 1_800_000_000_000L
    private fun airing(id: Int = 1, from: Long = 0, to: Long = 120_000) = Airing(id, 1, iso(t + from), iso(t + to), id, "movie", "Program $id", streamURL = "https://media.invalid/$id.mp4")
    @Test fun tuneInCutsAndLoopsMapToTheSameSourceOffsetsAsSwift() {
        val normal = airing()
        assertEquals(25_000, normal.offsetMs(t + 25_000))
        val cut = normal.copy(inPoint = 10.0, outPoint = 40.0)
        assertEquals(35_000, cut.offsetMs(t + 25_000))
        val loop = cut.copy(loop = true, airingKind = "fallback")
        assertEquals(15_000, loop.offsetMs(t + 65_000))
        assertTrue(PlaybackRules.repeatFallback(loop, t + 119_999))
        assertFalse(PlaybackRules.repeatFallback(loop, t + 120_000))
        assertFalse(PlaybackRules.repeatFallback(cut, t + 25_000))
    }
    @Test fun fallbackProgressDoesNotAdvanceDuringPauseOrBuffering() {
        val clock = FallbackClock(t + 65_000)
        assertEquals(t + 70_000, clock.advance(5_000, true))
        assertEquals(t + 70_000, clock.advance(100_000, false))
        assertEquals(t + 120_000, clock.advance(50_000, true))
        assertEquals(t + 120_000, clock.advance(-1_000, true))
    }
    @Test fun returnToLiveClampsAndSnapsToTheCurrentClock() {
        val now = t + 90_000
        assertEquals(t + 10_000, PlaybackRules.seekTarget(t, t + 10_000, now))
        assertEquals(now - 3001, PlaybackRules.seekTarget(now - 3001, t, now))
        for (requested in listOf(now - 3000, now, now + 100_000)) assertEquals(now, PlaybackRules.seekTarget(requested, t, now))
    }
    @Test fun queueRequiresContiguousPlayableSegmentsAndExtendsByID() {
        val first = airing(); val next = airing(2, 120_000, 240_000)
        val timeline = Timeline(listOf(next, first))
        assertEquals(next, timeline.queuedNext(first))
        assertEquals(next, timeline.at(t + 120_000))
        assertNull(timeline.at(t - 1))
        timeline.merge(listOf(next.copy(title = "Updated")))
        assertEquals(2, timeline.airings.size)
        assertEquals("Updated", timeline.next(first)?.title)
        for (replacement in listOf(next.copy(start = iso(t + 130_000)), next.copy(airingKind = "offAir"), next.copy(airingKind = "live"), next.copy(streamURL = null))) {
            assertNull(Timeline(listOf(first, replacement)).queuedNext(first))
        }
    }
    @Test fun watchedRequiresTheFirstMinuteOrStartOverAndCompletionOnce() {
        val tracker = WatchedTracker(); val full = airing()
        tracker.began(full, t + 60_000); assertTrue(tracker.finished(full)); assertFalse(tracker.finished(full))
        tracker.began(full, t + 60_001); assertFalse(tracker.finished(full))
        tracker.startOver(full); assertTrue(tracker.finished(full))
        for (item in listOf(full.copy(inPoint = 10.0), full.copy(outPoint = 30.0), full.copy(airingKind = "filler"), full.copy(airingKind = "fallback"))) {
            tracker.began(item, t); tracker.startOver(item); assertFalse(tracker.finished(item))
        }
        tracker.began(full, t); tracker.reset(); assertFalse(tracker.finished(full))
    }
    @Test fun channelNavigationAndKeypadMatchTVRules() {
        assertEquals(101, PlaybackRules.step(120, 1, listOf(105, 101, 120)))
        assertEquals(120, PlaybackRules.step(101, -1, listOf(105, 101, 120)))
        assertEquals(120, PlaybackRules.step(110, 1, listOf(105, 101, 120)))
        assertNull(PlaybackRules.step(1, 1, emptyList()))
        assertEquals(7, PlaybackRules.number("7")); assertEquals(999, PlaybackRules.number("999"))
        for (text in listOf("07", "0", "1000", "", "abc")) assertNull(PlaybackRules.number(text))
    }
    @Test fun addressesAreNormalizedAndCredentialsAreRejected() {
        assertEquals("http://nas:8090/", APIClient.serverAddress(" nas ").toString())
        assertEquals("https://nas/", APIClient.serverAddress("https://nas/path?q=1").toString())
        assertEquals("http://[::1]:8090/", APIClient.serverAddress("[::1]").toString())
        for (text in listOf("", "file:///tmp/a", "http://user:secret@nas", "http://nas:99999", "http://nas/#secret")) assertFails { APIClient.serverAddress(text) }
    }
    @Test fun transportKeepsLegacySettingsPathAndDoesNotCacheLiveResolution() = runBlocking {
        val calls = mutableListOf<String>()
        val client = APIClient(APIClient.serverAddress("nas")) { method, uri, _ ->
            calls += "$method ${uri.path}"
            if (uri.path.endsWith("/live/stream")) "{\"url\":\"https://cdn.invalid/${calls.size}.m3u8\"}" else "{}"
        }
        assertEquals(TVSettings(), client.settings())
        assertNotEquals(client.liveStream(1), client.liveStream(1))
        assertEquals(listOf("GET /api/settings/appletv", "GET /api/channels/1/live/stream", "GET /api/channels/1/live/stream"), calls)
    }
}
