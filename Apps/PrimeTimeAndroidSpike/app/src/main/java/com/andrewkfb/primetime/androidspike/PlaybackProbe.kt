package com.andrewkfb.primetime.androidspike

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import kotlin.math.roundToLong

/** Media3 counterpart of the tvOS PlaybackProbe: seek into A, play, and time the handoff to queued B. */
@OptIn(UnstableApi::class)
class PlaybackProbe(context: Context) {
    val player: ExoPlayer = ExoPlayer.Builder(context.applicationContext).build().apply {
        setSeekParameters(SeekParameters.EXACT)
    }
    var running by mutableStateOf(false)
        private set
    var status by mutableStateOf("Enter two direct-play MP4 URLs. Credentials are not saved.")
        private set
    val measurements = mutableStateListOf<String>()

    // One listener per run; removing it drops any events still queued from that run.
    private var run: Run? = null

    fun stop() {
        run?.let { player.removeListener(it) }
        run = null
        player.stop()
        player.clearMediaItems()
        running = false
    }

    fun release() {
        stop()
        player.release()
    }

    fun start(urlA: String, urlB: String, offset: String) {
        stop()
        measurements.clear()
        val a = mediaUri(urlA)
        val b = mediaUri(urlB)
        val seconds = offset.trim().toDoubleOrNull()
        if (a == null || b == null || seconds == null || !seconds.isFinite() || seconds < 0) {
            status = "Enter HTTP(S) URLs and a nonnegative offset."
            return
        }
        val newRun = Run((seconds * 1000).roundToLong())
        run = newRun
        player.addListener(newRun)
        running = true
        status = "Loading A and seeking…"
        player.playWhenReady = false
        player.setMediaItems(listOf(MediaItem.fromUri(a), MediaItem.fromUri(b)))
        player.prepare()
    }

    private enum class Phase { Loading, Seeking, Playing }

    private inner class Run(private val offsetMs: Long) : Player.Listener {
        private val requested = now()
        private var phase = Phase.Loading
        private var seekRequested = 0L
        private var firstA: Long? = null
        private var transitionToB: Long? = null
        private var firstB: Long? = null

        // A's duration arrives with the first non-placeholder timeline (MP4 index parsed),
        // the analogue of AVAsset.load(.duration); seek then instead of buffering from 0.
        override fun onTimelineChanged(timeline: Timeline, reason: Int) = maybeSeek()

        override fun onPlaybackStateChanged(playbackState: Int) {
            // Read the current state rather than the argument: seekTo masks it to BUFFERING,
            // so a READY event queued before the seek cannot complete it.
            val state = player.playbackState
            when (phase) {
                Phase.Loading -> maybeSeek()
                Phase.Seeking -> if (state == Player.STATE_READY) {
                    record("Seek call → completion (READY)", now() - seekRequested)
                    phase = Phase.Playing
                    status = "Playing A; B is queued"
                    player.play()
                }
                Phase.Playing -> if (state == Player.STATE_ENDED) {
                    val sawB = firstB != null
                    stop()
                    status = if (sawB) "Finished. Record the visible/audio result." else "Finished without a B frame sample."
                }
            }
        }

        override fun onRenderedFirstFrame() {
            val t = now()
            when {
                phase == Phase.Loading -> Unit // A frame at position 0 before the seek; not part of the probe.
                firstA == null -> {
                    firstA = t
                    record("Request → first rendered A frame", t - requested)
                    record("Seek call → first rendered A frame", t - seekRequested)
                }
                // The video renderer reports a first frame again after the A→B stream change.
                firstB == null && phase == Phase.Playing -> {
                    firstB = t
                    status = "Playing B"
                    recordHandoff()
                }
            }
        }

        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            if (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO && player.currentMediaItemIndex == 1 && transitionToB == null) {
                if (firstA == null) measurements.add("No A frame rendered; handoff measurement invalid.")
                transitionToB = now()
                recordHandoff()
            }
        }

        override fun onPlayerError(error: PlaybackException) {
            // error.message and its causes can contain the request URL; log only the code.
            Log.w(TAG, "Playback error: ${error.errorCodeName}")
            val loadingA = phase != Phase.Playing
            stop()
            status = if (loadingA) {
                "Could not load A. Check its URL, credentials and MP4 compatibility."
            } else {
                "Playback failed. Check direct-play support, credentials and network access."
            }
        }

        private fun maybeSeek() {
            if (phase != Phase.Loading) return
            val timeline = player.currentTimeline
            if (timeline.isEmpty) return
            val window = timeline.getWindow(0, Timeline.Window())
            if (window.isPlaceholder) return
            if (window.durationMs == C.TIME_UNSET || offsetMs >= window.durationMs) {
                stop()
                status = "Offset must be before the end of A."
                return
            }
            if (!window.isSeekable) {
                stop()
                status = "A is not seekable. Use a direct-play MP4 with an index."
                return
            }
            phase = Phase.Seeking
            seekRequested = now()
            player.seekTo(0, offsetMs)
        }

        // The item transition stands in for "last A frame": it fires when the playback position
        // crosses into B. Both callbacks are posted to the main thread, so the result can be
        // slightly negative when B's first frame is reported before the transition.
        private fun recordHandoff() {
            val transition = transitionToB ?: return
            val b = firstB ?: return
            record("Last A → first B frame (proxy: item transition → B first frame)", b - transition)
        }
    }

    private fun mediaUri(text: String): Uri? {
        val uri = Uri.parse(text.trim())
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https" || uri.host.isNullOrEmpty()) return null
        return uri
    }

    private fun record(label: String, nanos: Long) {
        val line = "$label: ${nanos / 1_000_000} ms"
        measurements.add(line)
        Log.i(TAG, line)
    }

    private fun now() = SystemClock.elapsedRealtimeNanos()

    private companion object {
        const val TAG = "PrimeTimeProbe"
    }
}
