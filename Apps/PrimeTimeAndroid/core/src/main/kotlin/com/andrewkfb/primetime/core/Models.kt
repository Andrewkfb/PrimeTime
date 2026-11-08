package com.andrewkfb.primetime.core

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.time.Instant

val wireJSON = Json { ignoreUnknownKeys = true; encodeDefaults = true }
fun millis(iso: String): Long = Instant.parse(iso).toEpochMilli()
fun iso(time: Long): String = Instant.ofEpochMilli(time).toString()

@Serializable data class Health(val status: String, val milestone: String = "")
@Serializable data class Channel(val id: Int, val number: Int, val name: String, val logoURL: String = "",
    val favorite: Boolean = false, val groupIDs: List<Int> = emptyList(), val orderMode: String = "custom", val entryCount: Int = 0)
@Serializable data class ChannelGroup(val id: Int, val name: String, val channelCount: Int = 0)
@Serializable data class ChannelList(val channels: List<Channel>, val groups: List<ChannelGroup> = emptyList())
@Serializable data class Airing(val id: Int, val channelID: Int, val start: String, val end: String, val itemID: Int,
    val kind: String, val title: String, val subtitle: String? = null, val seriesTitle: String? = null,
    val imageURL: String? = null, val streamURL: String? = null, val airingKind: String? = null,
    val inPoint: Double? = null, val outPoint: Double? = null, val loop: Boolean? = null,
    val guideGroup: String? = null, val guideTitle: String? = null, val guideHidden: Boolean? = null,
    val seasonNumber: Int? = null, val episodeNumber: Int? = null, val year: Int? = null,
    val officialRating: String? = null, val overview: String? = null) {
    val startMs: Long get() = millis(start)
    val endMs: Long get() = millis(end)
    val isLive: Boolean get() = airingKind == "live"
    val isOffAir: Boolean get() = airingKind == "offAir"
    val completeProgram: Boolean get() = (airingKind ?: "program") == "program" && (inPoint ?: 0.0) == 0.0 && outPoint == null
    fun offsetMs(at: Long): Long {
        val elapsed = (at - startMs).coerceAtLeast(0)
        val point = ((inPoint ?: 0.0) * 1000).toLong()
        val length = ((outPoint ?: 0.0) * 1000).toLong() - point
        return point + if (loop == true && length > 0) elapsed % length else elapsed
    }
}
@Serializable data class GuideChannel(val channel: Channel, val airings: List<Airing>)
@Serializable data class Guide(val from: String, val to: String, val totalChannels: Int, val channels: List<GuideChannel>)
@Serializable data class Now(val channel: Channel, val current: Airing? = null, val next: Airing? = null)
@Serializable data class TVSettings(val bootToLastChannel: Boolean = true, val bannerSeconds: Int = 5,
    val guideWindowMinutes: Int = 150, val transition: String = "static", val transitionClipItemID: Int? = null,
    val transitionWaitForReady: Boolean = true, val transitionSound: Boolean = false, val holdToJumpSeconds: Int = 2,
    val autoPlay: String = "next")
@Serializable data class LiveStatus(val state: String, val title: String? = null, val watchURL: String? = null,
    val startedAt: String? = null, val checkedAt: String? = null, val message: String? = null)
@Serializable data class LiveCreator(val url: String, val platform: String, val quality: String = "best")
@Serializable data class LiveChannelStatus(val creator: LiveCreator, val status: LiveStatus)
@Serializable data class Stream(val url: String)
@Serializable data class Favorite(val favorite: Boolean)
@Serializable data class Problem(val itemID: Int, val channelID: Int?, val airingID: Int?, val message: String)
@Serializable data class LibraryItem(val id: Int, val kind: String, val title: String, val subtitle: String? = null,
    val imageURL: String? = null, val runtimeTicks: Long? = null, val positionTicks: Long = 0,
    val played: Boolean = false, val favorite: Boolean = false, val seasonNumber: Int? = null,
    val episodeNumber: Int? = null, val playable: Boolean = true)
@Serializable data class Shelf(val title: String, val items: List<LibraryItem>)
val LibraryItem.artworkAspectRatio: Float get() = when (kind) {
    "primeCollection", "jellyfinCollection", "episode" -> 16f / 9
    "video", "videoGroup" -> 4f / 3
    else -> 2f / 3
}
@Serializable data class LibraryHome(val shelves: List<Shelf>)
@Serializable data class WatchChannel(val number: Int, val name: String, val current: Boolean, val starts: String)
@Serializable data class Detail(val item: LibraryItem, val overview: String? = null, val streamURL: String? = null,
    val children: List<LibraryItem> = emptyList(), val similar: List<LibraryItem> = emptyList(),
    val channels: List<WatchChannel> = emptyList(), val nextItemID: Int? = null,
    val numberedCourse: Boolean = false, val autoPlay: String? = null, val siblings: List<LibraryItem>? = null, val folders: List<LibraryItem>? = null, val parent: LibraryItem? = null)
@Serializable data class PlaybackEvent(val kind: String, val positionTicks: Long, val paused: Boolean = false,
    val ended: Boolean = false, val sessionID: String? = null)
