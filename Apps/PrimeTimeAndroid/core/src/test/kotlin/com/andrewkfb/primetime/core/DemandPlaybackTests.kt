package com.andrewkfb.primetime.core

import kotlin.test.*
import kotlinx.coroutines.*
import kotlinx.serialization.encodeToString

class DemandPlaybackTests {
    private fun episode(id: Int, season: Int = 1) = LibraryItem(id, "episode", "Episode $id", seasonNumber = season)
    private val items = listOf(episode(1), episode(2), episode(3, 2))
    @Test fun directAndParentEntryPointsKeepSeasonAndVideoOrdering() {
        val show = Detail(LibraryItem(10, "series", "Show"), children = items, nextItemID = 1)
        for (parent in listOf(null, show)) {
            val plan = assertNotNull(DemandPlan.make(Detail(items[0], siblings = items), parent, TVSettings()))
            assertEquals(listOf(1, 2), listOf(plan.first.id) + plan.remaining.map { it.id })
        }
        assertEquals(listOf(2), DemandPlan.make(show, null, TVSettings())?.remaining?.map { it.id })
        val videos = items.map { it.copy(kind = "video", seasonNumber = null) }
        assertEquals(listOf(2, 3), DemandPlan.make(Detail(videos[0], siblings = videos), null, TVSettings())?.remaining?.map { it.id })
    }
    @Test fun shuffledContainersKeepEveryEligibleItemOnceAndStartAtPermutationHead() {
        for (kind in listOf("series", "videoGroup", "primeCollection")) {
            val context = Detail(LibraryItem(10, kind, "Container"), children = items + items[0] + episode(4).copy(playable = false), nextItemID = 1)
            val plan = assertNotNull(DemandPlan.make(context, null, TVSettings(), true) { it.reversed() })
            assertEquals(listOf(3, 2, 1), listOf(plan.first.id) + plan.remaining.map { it.id })
        }
    }
    @Test fun collectionPolicyAndBrowseOnlyDoNotAdoptNaturalEpisodeQueue() {
        val ordered = Detail(LibraryItem(10, "primeCollection", "Collection"), children = listOf(items[0], items[2], items[1]), nextItemID = 1, autoPlay = "prompt")
        val context = Detail(items[0], siblings = items)
        val plan = assertNotNull(DemandPlan.make(context, ordered, TVSettings()))
        assertEquals(listOf(3, 2), plan.remaining.map { it.id }); assertEquals("prompt", plan.autoPlay)
        val browse = ordered.copy(nextItemID = null, autoPlay = null)
        assertNull(DemandPlan.make(browse, null, TVSettings()))
        assertTrue(assertNotNull(DemandPlan.make(context, browse, TVSettings())).remaining.isEmpty())
        assertEquals(listOf(2, 3, 1), assertNotNull(DemandPlan.make(browse, null, TVSettings(), true) { it.reversed() }).let { listOf(it.first.id) + it.remaining.map { child -> child.id } })
        assertEquals("off", DemandPlan.make(context, null, TVSettings(autoPlay = "off"))?.autoPlay)
    }
    @Test fun cancellationAndNavigationDiscardSlowResponsesAtEitherFetch() = runBlocking {
        // Invalidate once while resolving a container, once while resolving its chosen leaf.
        for (slowCall in listOf(1, 2)) {
            val entered = CompletableDeferred<Unit>(); val release = CompletableDeferred<Unit>()
            var calls = 0
            val client = APIClient(APIClient.serverAddress("fixture")) { _, _, _ ->
                calls++
                if (calls == slowCall) { entered.complete(Unit); withContext(NonCancellable) { release.await() } }
                wireJSON.encodeToString(if (calls == 1) Detail(LibraryItem(10, "series", "Show"), children = items, nextItemID = 1) else Detail(items[0], streamURL = "https://media.invalid/1.mp4"))
            }
            val requests = DemandRequests()
            val pending = async { requests.resolve(LibraryItem(10, "series", "Show"), client, TVSettings(), null, false) }
            entered.await(); requests.invalidate(); release.complete(Unit)
            assertNull(pending.await())
        }
        val entered = CompletableDeferred<Unit>(); val release = CompletableDeferred<Unit>()
        val client = APIClient(APIClient.serverAddress("fixture")) { _, _, _ ->
            entered.complete(Unit); withContext(NonCancellable) { release.await() }
            wireJSON.encodeToString(Detail(items[0], streamURL = "https://media.invalid/1.mp4"))
        }
        val pending = async { DemandRequests().resolve(items[0], client, TVSettings(), null, false) }
        entered.await(); pending.cancel(); release.complete(Unit)
        assertFailsWith<CancellationException> { pending.await() }
        Unit
    }
    @Test fun latestSelectionWinsEvenWhenOlderRequestFinishesLast() = runBlocking {
        val entered = CompletableDeferred<Unit>(); val release = CompletableDeferred<Unit>()
        val client = APIClient(APIClient.serverAddress("fixture")) { _, uri, _ ->
            val first = uri.path.endsWith("/1")
            if (first) { entered.complete(Unit); release.await() }
            wireJSON.encodeToString(Detail(items[if (first) 0 else 1], streamURL = "https://media.invalid/video.mp4"))
        }
        val requests = DemandRequests()
        val old = async { requests.resolve(items[0], client, TVSettings(), null, false) }
        entered.await()
        assertEquals(2, requests.resolve(items[1], client, TVSettings(), null, false)?.detail?.item?.id)
        release.complete(Unit); assertNull(old.await())
    }
    @Test fun artworkAndBannerFieldsMatchServerContract() {
        assertEquals(2f / 3, items[0].copy(kind = "movie").artworkAspectRatio)
        assertEquals(16f / 9, items[0].artworkAspectRatio)
        assertEquals(4f / 3, items[0].copy(kind = "videoGroup").artworkAspectRatio)
        for (kind in listOf("primeCollection", "jellyfinCollection")) assertEquals(16f / 9, items[0].copy(kind = kind).artworkAspectRatio)
        val airing = wireJSON.decodeFromString<Airing>("""{"id":1,"channelID":1,"itemID":1,"start":"2026-10-25T00:00:00Z","end":"2026-10-25T01:00:00Z","kind":"episode","title":"Pilot","seasonNumber":1,"episodeNumber":2,"year":2004,"officialRating":"TV-14"}""")
        assertEquals(2004, airing.year); assertEquals("TV-14", airing.officialRating); assertEquals(2, airing.episodeNumber)
    }
}
