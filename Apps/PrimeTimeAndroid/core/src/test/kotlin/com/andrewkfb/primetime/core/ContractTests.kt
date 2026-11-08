package com.andrewkfb.primetime.core

import kotlin.test.*

/** The same checked-in JSON is compared with actual Swift route responses by ContractTests.swift. */
class ContractTests {
    private inline fun <reified T> fixture(name: String): T {
        val text = checkNotNull(javaClass.classLoader.getResource("$name.json")) { "Missing shared fixture: $name" }.readText()
        return wireJSON.decodeFromString(text)
    }
    @Test fun serverChannelsAndGuideDecodeWithStableIDsAndISOTime() {
        val channels = fixture<ChannelList>("channels")
        val guide = fixture<Guide>("guide")
        assertEquals(channels.channels.first().id, guide.channels.first().channel.id)
        assertEquals(101, guide.channels.first().channel.number)
        assertEquals(100, guide.channels.first().airings.first().itemID)
        assertTrue(guide.channels.first().airings.first().endMs > guide.channels.first().airings.first().startMs)
    }
    @Test fun serverNowSettingsAndLiveStatusDecode() {
        assertEquals(100, fixture<Now>("now").current?.itemID)
        assertEquals(TVSettings(), fixture("settings"))
        assertEquals("checking", fixture<LiveChannelStatus>("live-status").status.state)
    }
    @Test fun serverLibraryAndDetailDecodeNullableURLsAndUserState() {
        val home = fixture<LibraryHome>("ondemand")
        assertTrue(home.shelves.any { it.title == "Movies" && it.items.any { movie -> movie.id == 100 } })
        val detail = fixture<Detail>("detail")
        assertEquals("Contract Movie", detail.item.title)
        assertEquals(300_000_000L, detail.item.positionTicks)
        assertNull(detail.streamURL)
        assertTrue(detail.item.favorite)
    }
    @Test fun nestedFolderNavigationDoesNotEnterThePlaybackQueue() {
        val detail = wireJSON.decodeFromString<Detail>("""{
          "item":{"id":10,"kind":"videoGroup","title":"Course"},
          "children":[{"id":1,"kind":"video","title":"One"},{"id":2,"kind":"video","title":"Two"}],
          "folders":[{"id":11,"kind":"videoGroup","title":"Chapter"}],
          "parent":{"id":9,"kind":"videoGroup","title":"Parent"},"nextItemID":1
        }""")
        assertEquals(11, detail.folders?.single()?.id)
        assertEquals(9, detail.parent?.id)
        val plan = assertNotNull(DemandPlan.make(detail, null, TVSettings()))
        assertEquals(1, plan.first.id)
        assertEquals(listOf(2), plan.remaining.map { it.id })
        assertNull(fixture<Detail>("detail").folders)
    }

}
