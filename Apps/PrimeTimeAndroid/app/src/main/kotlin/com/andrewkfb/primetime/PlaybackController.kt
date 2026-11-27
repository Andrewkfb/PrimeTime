@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.content.Context
import android.os.SystemClock
import androidx.compose.runtime.*
import androidx.media3.common.*
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import com.andrewkfb.primetime.core.*
import com.andrewkfb.primetime.core.Timeline
import kotlinx.coroutines.*
import java.time.ZonedDateTime
import java.util.UUID

/** AV/media operations stay here; schedule coordinates and watched/queue rules live in :core. */
class PlaybackController(context: Context, private val scope: CoroutineScope) {
    val player = ExoPlayer.Builder(context).build().apply { setSeekParameters(SeekParameters.EXACT) }
    val tracks = PlaybackTracks(context, player)
    var channel by mutableStateOf<Channel?>(null); private set
    var current by mutableStateOf<Airing?>(null); private set
    var onDemand by mutableStateOf<Detail?>(null); private set
    var nextPrompt by mutableStateOf(false); private set
    var message by mutableStateOf<String?>(null); private set
    var paused by mutableStateOf(false); private set
    var ready by mutableStateOf(false); private set
    var position by mutableLongStateOf(System.currentTimeMillis()); private set
    var behindMs by mutableLongStateOf(0); private set
    var elapsedMs by mutableLongStateOf(0); private set
    var durationMs by mutableLongStateOf(0); private set
    var onFinished: (() -> Unit)? = null
    var onChanged: (() -> Unit)? = null
    var onProgramEnded: (() -> Boolean)? = null
    val hasScheduledProgram: Boolean get() = current?.let { (it.airingKind ?: "program") == "program" } == true
    var stopsAfterProgram = false
        set(value) {
            field = value
            if (value && hasScheduledProgram) {
                val nextIndex = player.currentMediaItemIndex + 1
                if (nextIndex in 1 until player.mediaItemCount) player.removeMediaItems(nextIndex, player.mediaItemCount)
            }
        }
    private var api: APIClient? = null
    private var timeline = Timeline()
    private val watched = WatchedTracker()
    private var run = 0
    private var loading = false
    private var job: Job? = null
    private var fallbackClock: FallbackClock? = null
    private var nextItems = mutableListOf<LibraryItem>()
    private var autoPlay = "next"
    private var session: String? = null
    private var lastLiveCheck = 0L
    private var lastReport = 0L
    private var extending = false
    private var checkingLive = false
    private var adjustLiveOnReady = false
    private var inBackground = false
    private val demandRequests = DemandRequests()

    init {
        player.addListener(object : Player.Listener {
            override fun onRenderedFirstFrame() { ready = true }
            override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                if (loading || onDemand != null || reason !in listOf(Player.MEDIA_ITEM_TRANSITION_REASON_AUTO, Player.MEDIA_ITEM_TRANSITION_REASON_SEEK)) return
                val previous = current
                val airing = timeline.airings.firstOrNull { it.id.toString() == item?.mediaId } ?: return
                if (previous != null) complete(previous)
                current = airing
                position = airing.startMs
                fallbackClock = if (airing.loop == true) FallbackClock(position) else null
                player.repeatMode = if (airing.loop == true) Player.REPEAT_MODE_ONE else Player.REPEAT_MODE_OFF
                watched.began(airing, position)
                if (player.currentMediaItemIndex > 0) player.removeMediaItems(0, player.currentMediaItemIndex)
                queueNext()
                onChanged?.invoke()
            }
            override fun onPlaybackStateChanged(state: Int) {
                if (!loading && state == Player.STATE_READY && adjustLiveOnReady) {
                    adjustLiveOnReady = false
                    current?.takeUnless { it.isLive }?.let { airing ->
                        val now = System.currentTimeMillis()
                        if (now >= airing.endMs) { retune(null); return }
                        val desired = airing.offsetMs(now) - ((airing.inPoint ?: 0.0) * 1000).toLong()
                        if (kotlin.math.abs(desired - player.currentPosition) > 500) player.seekTo(desired)
                        position = now
                        fallbackClock = if (airing.loop == true) FallbackClock(now) else null
                        watched.began(airing, now)
                    }
                }
                if (loading || state != Player.STATE_ENDED) return
                val token = run
                if (onDemand != null) scope.launch { if (token == run && onDemand != null) demandEnded() }
                else current?.let { airing ->
                    complete(airing)
                    if (stopsAfterProgram && hasScheduledProgram && onProgramEnded?.invoke() == true) return
                    val target = if (behindMs > PlaybackRules.LIVE_TOLERANCE_MS || paused) airing.endMs else null
                    retune(target)
                }
            }
            override fun onPlayerError(error: PlaybackException) {
                ready = false
                message = if (onDemand != null) "This item could not play. Go back and try again." else "Playback unavailable. Retrying…"
                val airing = current
                if (airing != null) {
                    val token = run
                    scope.launch {
                        runCatching { api?.problem(airing, error.errorCodeName) }
                        delay(if (airing.isLive) 10_000 else (airing.endMs - System.currentTimeMillis()).coerceAtLeast(1_000))
                        if (token == run) retune(null)
                    }
                    watched.reset()
                }
            }
        })
        scope.launch {
            var lastTick = SystemClock.elapsedRealtime()
            while (isActive) {
                delay(250)
                val monotonic = SystemClock.elapsedRealtime()
                val delta = monotonic - lastTick; lastTick = monotonic
                tick(delta)
            }
        }
    }

    fun tune(selected: Channel, client: APIClient) {
        cancelPendingDemand()
        stopDemand()
        api = client; channel = selected
        paused = false; watched.reset(); lastLiveCheck = 0
        retune(null)
    }

    private fun retune(target: Long?) {
        val client = api ?: return
        val selected = channel ?: return
        run += 1; val token = run
        job?.cancel()
        loading = true; ready = false; current = null; message = "Tuning…"
        player.stop(); player.clearMediaItems(); fallbackClock = null
        job = scope.launch {
            try {
                val now = System.currentTimeMillis()
                val midnight = ZonedDateTime.now().toLocalDate().atStartOfDay(ZonedDateTime.now().zone).toInstant().toEpochMilli()
                val from = minOf(midnight, target ?: now)
                val guide = client.guide(from, now + 4 * 3600_000, number = selected.number, raw = true)
                if (token != run) return@launch
                timeline = Timeline(guide.channels.firstOrNull { it.channel.id == selected.id }?.airings ?: emptyList())
                playAt(target, token)
            } catch (cancel: CancellationException) { throw cancel }
            catch (_: Exception) {
                if (token == run) { loading = false; message = "Can't reach PrimeTime. Retrying…"; delay(10_000); if (token == run) retune(target) }
            }
        }
    }

    private suspend fun playAt(target: Long?, token: Int) {
        val client = api ?: return
        val aim = target ?: System.currentTimeMillis()
        val airing = timeline.at(aim)
        if (airing == null || airing.isOffAir) {
            loading = false; current = airing
            val next = airing?.let(timeline::next) ?: timeline.upcoming(aim)
            message = next?.let { "Off air · next ${it.title}" } ?: "Nothing scheduled"
            delay(((airing?.endMs ?: next?.startMs ?: (aim + 60_000)) - aim).coerceAtLeast(1_000))
            if (token == run) retune(if (target == null) null else airing?.endMs ?: next?.startMs)
            return
        }
        val stream = if (airing.isLive) client.liveStream(airing.channelID) else airing.streamURL
        if (stream.isNullOrBlank()) {
            loading = false; current = airing
            message = "No playable stream. Check Jellyfin playback credentials in web Settings."
            delay(10_000)
            if (token == run) retune(target)
            return
        }
        if (token != run) return
        val start = target ?: System.currentTimeMillis()
        if (!airing.isLive && start >= airing.endMs) { playAt(target, token); return }
        current = airing; message = null; position = start; adjustLiveOnReady = target == null && !airing.isLive
        fallbackClock = if (airing.loop == true) FallbackClock(start) else null
        val item = mediaItem(airing, client.url(stream))
        player.setMediaItem(item)
        player.repeatMode = if (airing.loop == true) Player.REPEAT_MODE_ONE else Player.REPEAT_MODE_OFF
        if (!airing.isLive) {
            // ExoPlayer positions are relative to the clipping start.
            player.seekTo((airing.offsetMs(start) - ((airing.inPoint ?: 0.0) * 1000).toLong()).coerceAtLeast(0))
            if (!adjustLiveOnReady) watched.began(airing, start)
        }
        player.prepare(); loading = false
        player.playWhenReady = !paused
        queueNext(); onChanged?.invoke()
    }

    private fun mediaItem(airing: Airing, url: String): MediaItem {
        val clip = MediaItem.ClippingConfiguration.Builder().setStartPositionMs(((airing.inPoint ?: 0.0) * 1000).toLong())
        airing.outPoint?.let { clip.setEndPositionMs((it * 1000).toLong()) }
        return MediaItem.Builder().setMediaId(airing.id.toString()).setUri(url).setClippingConfiguration(clip.build())
            .setMediaMetadata(MediaMetadata.Builder().setTitle(airing.title).setArtist(channel?.name).build()).build()
    }

    private fun queueNext() {
        val client = api ?: return
        val airing = current ?: return
        if (player.mediaItemCount >= 2 || airing.isLive || stopsAfterProgram && hasScheduledProgram) return
        val next = timeline.queuedNext(airing)
        if (next != null) player.addMediaItem(mediaItem(next, client.url(next.streamURL!!)))
        else if (timeline.next(airing) == null && !extending) {
            val token = run; val selected = channel ?: return
            extending = true
            scope.launch {
                try {
                    val more = client.guide(airing.startMs, maxOf(airing.endMs, System.currentTimeMillis()) + 4 * 3600_000, number = selected.number, raw = true)
                    if (token == run) {
                        timeline.merge(more.channels.firstOrNull()?.airings ?: emptyList())
                        if (current?.id == airing.id && !(stopsAfterProgram && hasScheduledProgram)) {
                            timeline.queuedNext(airing)?.let { if (player.mediaItemCount < 2) player.addMediaItem(mediaItem(it, client.url(it.streamURL!!))) }
                        }
                    }
                } catch (_: Exception) { /* next tick retries extension */ }
                finally { extending = false }
            }
        }
    }

    private fun tick(delta: Long) {
        if (inBackground) return
        val now = System.currentTimeMillis()
        if (onDemand != null) {
            elapsedMs = player.currentPosition.coerceAtLeast(0)
            durationMs = player.duration.takeIf { it != C.TIME_UNSET } ?: 0
            if (now - lastReport > 10_000) { lastReport = now; reportDemand("progress") }
            return
        }
        val airing = current
        if (airing != null && !loading) {
            if (!paused) {
                position = when {
                    airing.isLive -> now - (player.duration.takeIf { it != C.TIME_UNSET }?.minus(player.currentPosition)?.coerceAtLeast(0) ?: 0)
                    airing.loop == true -> fallbackClock?.advance(delta, player.isPlaying) ?: position
                    else -> airing.startMs + player.currentPosition
                }
                if (airing.loop == true && !PlaybackRules.repeatFallback(airing, position)) {
                    player.repeatMode = Player.REPEAT_MODE_OFF
                    if (player.hasNextMediaItem()) player.seekToNextMediaItem() else retune(if (now - position > 3_000) airing.endMs else null)
                    return
                }
            }
            behindMs = (now - position).coerceAtLeast(0)
            queueNext()
        }
        if (channel != null && !loading && !checkingLive && now - lastLiveCheck > 60_000) {
            lastLiveCheck = now; checkingLive = true; val token = run
            scope.launch {
                try {
                    val response = api?.now(channel!!.id)
                    if (token == run && response != null && (response.current?.isLive == true) != (current?.isLive == true)) retune(null)
                } catch (_: Exception) { /* normal polling retries */ }
                finally { checkingLive = false }
            }
        }
    }

    fun nextAiring(): Airing? = current?.let(timeline::next)
    fun watchingFromStart(): Boolean = current?.let { watched.isWatching(it) } == true

    private fun complete(airing: Airing) {
        if (watched.finished(airing)) scope.launch { runCatching { api?.watched(airing.itemID) }.onFailure { message = "Couldn't save watched state." } }
    }

    fun togglePause() { paused = !paused; player.playWhenReady = !paused; if (onDemand != null) reportDemand("progress") }
    fun skip(seconds: Int) {
        if (onDemand != null) { player.seekTo((player.currentPosition + seconds * 1000L).coerceIn(0, (durationMs - 1_000).coerceAtLeast(0))); return }
        val airing = current ?: return
        if (airing.isLive) { player.seekTo((player.currentPosition + seconds * 1000L).coerceIn(0, player.duration.takeIf { it > 0 } ?: player.currentPosition)); return }
        seek(position + seconds * 1000L)
    }
    fun startOver() {
        if (onDemand != null) { player.seekTo(0); paused = false; player.play(); return }
        current?.takeUnless { it.isLive }?.let { watched.startOver(it); seek(it.startMs) }
    }
    fun returnToLive() { paused = false; retune(null) }
    fun foreground() { inBackground = false; if (!paused) { if (onDemand != null) player.play() else if (channel != null) { watched.reset(); retune(null) } } }
    fun background() { inBackground = true; if (onDemand != null) reportDemand("progress"); player.pause() }
    private fun seek(requested: Long) {
        val airing = current ?: return
        val target = PlaybackRules.seekTarget(requested, timeline.airings.firstOrNull()?.startMs ?: airing.startMs, System.currentTimeMillis())
        if (System.currentTimeMillis() - target <= 3_000) paused = false
        if (target >= airing.startMs && target < airing.endMs) {
            player.seekTo(airing.offsetMs(target) - ((airing.inPoint ?: 0.0) * 1000).toLong())
            position = target; fallbackClock = if (airing.loop == true) FallbackClock(target) else null
            player.playWhenReady = !paused
        } else retune(target)
    }

    fun cancelPendingDemand() { demandRequests.invalidate() }
    suspend fun startDemand(selected: LibraryItem, client: APIClient, settings: TVSettings, parent: Detail?, beginning: Boolean = false, shuffled: Boolean = false): Boolean {
        val resolved = demandRequests.resolve(selected, client, settings, parent, shuffled) ?: return false
        autoPlay = resolved.plan.autoPlay
        nextItems = resolved.plan.remaining.toMutableList()
        api = client
        playDemand(resolved.detail, beginning)
        return true
    }
    private suspend fun playDemand(detail: Detail, beginning: Boolean) {
        check(!detail.streamURL.isNullOrBlank()) { "This item cannot direct-play." }
        stopDemand(); run += 1; job?.cancel(); channel = null; current = null; watched.reset()
        loading = true; ready = false; adjustLiveOnReady = false; onDemand = detail; nextPrompt = false; paused = false; message = null
        session = UUID.randomUUID().toString()
        player.repeatMode = Player.REPEAT_MODE_OFF
        player.setMediaItem(MediaItem.Builder().setUri(api!!.url(detail.streamURL!!))
            .setMediaMetadata(MediaMetadata.Builder().setTitle(detail.item.title).setSubtitle(detail.item.subtitle).build()).build())
        player.seekTo(if (beginning) 0 else detail.item.positionTicks / 10_000)
        player.prepare(); loading = false; player.play(); lastReport = System.currentTimeMillis()
        reportDemand("started")
    }
    private fun reportDemand(kind: String, ended: Boolean = false) {
        val detail = onDemand ?: return; val client = api ?: return
        val event = PlaybackEvent(kind, if (ended) detail.item.runtimeTicks ?: 0 else player.currentPosition.coerceAtLeast(0) * 10_000, paused || inBackground, ended, session)
        scope.launch { runCatching { client.playback(detail.item.id, event) }.onFailure { message = "Couldn't save watch progress." } }
    }
    private suspend fun demandEnded() {
        reportDemand("stopped", true); onDemand = null; session = null
        if (onProgramEnded?.invoke() == true) return
        if (nextItems.isEmpty() || autoPlay == "off") { onFinished?.invoke(); return }
        if (autoPlay == "prompt") nextPrompt = true else playNext()
    }
    fun nextTitle(): String? = nextItems.firstOrNull()?.title
    suspend fun playNext() {
        val next = nextItems.firstOrNull() ?: return
        val client = api ?: return
        val resolved = demandRequests.resolve(next, client, TVSettings(), null, false) ?: return
        nextItems.removeAt(0)
        playDemand(resolved.detail, false)
    }
    fun stopDemand() { if (onDemand != null) reportDemand("stopped"); onDemand = null; session = null; nextPrompt = false }
    fun stop() { cancelPendingDemand(); nextItems.clear(); stopDemand(); run += 1; job?.cancel(); channel = null; current = null; player.stop(); player.clearMediaItems() }
    fun release() { stop(); player.release() }
}
