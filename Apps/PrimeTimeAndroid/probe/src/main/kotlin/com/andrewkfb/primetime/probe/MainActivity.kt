@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime.probe

import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.*
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import androidx.media3.ui.PlayerView
import java.net.URI
import java.util.concurrent.atomic.AtomicLong

/** URLs remain in memory. Diagnostics never include URLs, tokens, or exception messages. */
class MainActivity : ComponentActivity() {
    private lateinit var player: ExoPlayer
    private var lines by mutableStateOf(listOf("Enter A and B; choose an offset near A's end."))
    private var requestAt = 0L
    private var seekAt = 0L
    private val transitionAt = AtomicLong(-1L)
    private var seekReady = false
    private var firstA = false
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        player = ExoPlayer.Builder(this).build().apply { setSeekParameters(SeekParameters.EXACT) }
        // A reused codec need not emit onRenderedFirstFrame for B. Sample the next frame's metadata
        // after the AUTO transition instead; this is deliberately labeled a callback proxy.
        val mainHandler = Handler(Looper.getMainLooper())
        player.setVideoFrameMetadataListener { _, _, _, _ ->
            val transition = transitionAt.getAndSet(-1L)
            if (transition >= 0) {
                val delta = SystemClock.elapsedRealtime() - transition
                mainHandler.post { line("AUTO transition → next frame callback (proxy): $delta ms") }
            }
        }
        player.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_READY && !seekReady && player.currentMediaItemIndex == 0) {
                    seekReady = true; line("Seek → READY: ${SystemClock.elapsedRealtime() - seekAt} ms")
                }
            }
            override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                if (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO && player.currentMediaItemIndex == 1) transitionAt.set(SystemClock.elapsedRealtime())
            }
            override fun onRenderedFirstFrame() {
                val now = SystemClock.elapsedRealtime()
                if (player.currentMediaItemIndex == 0 && !firstA) {
                    firstA = true; line("Request → first A frame: ${now - requestAt} ms"); line("Seek → first A frame: ${now - seekAt} ms")
                }
            }
            override fun onPlayerError(error: PlaybackException) { line("Playback failed: ${error.errorCodeName}") }
        })
        setContent {
            var a by remember { mutableStateOf(intent.getStringExtra("SPIKE_URL_A") ?: "") }
            var b by remember { mutableStateOf(intent.getStringExtra("SPIKE_URL_B") ?: "") }
            var offset by remember { mutableStateOf(intent.getStringExtra("SPIKE_OFFSET") ?: "0") }
            MaterialTheme(colorScheme = darkColorScheme()) {
                Column(Modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("PrimeTime · Media3 handoff probe")
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        OutlinedTextField(a, { a = it }, label = { Text("MP4 A") }, singleLine = true, modifier = Modifier.weight(1f))
                        OutlinedTextField(b, { b = it }, label = { Text("MP4 B") }, singleLine = true, modifier = Modifier.weight(1f))
                        OutlinedTextField(offset, { offset = it }, label = { Text("Offset (s)") }, singleLine = true, modifier = Modifier.width(120.dp))
                        androidx.tv.material3.Button(onClick = { play(a, b, offset) }) { Text("Play A → B") }
                    }
                    Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(20.dp)) {
                        AndroidView(factory = { PlayerView(it).apply { useController = false; player = this@MainActivity.player } }, modifier = Modifier.weight(1f).fillMaxHeight())
                        Column(Modifier.width(350.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) { lines.forEach { Text(it) } }
                    }
                    Text("Callback timings are proxies. Record visible black/frozen frames and audible gaps separately.")
                }
                LaunchedEffect(Unit) { if (intent.getBooleanExtra("SPIKE_AUTOSTART", false)) play(a, b, offset) }
            }
        }
    }
    private fun line(value: String) { lines = (lines + value).takeLast(10); Log.i("PrimeTimeProbe", value) }
    private fun play(a: String, b: String, offset: String) {
        val seconds = offset.toDoubleOrNull()
        if (seconds == null || !seconds.isFinite() || seconds < 0 || !listOf(a, b).all { runCatching { URI(it).scheme in listOf("http", "https") && URI(it).host != null }.getOrDefault(false) }) {
            line("Use HTTP(S) URLs and a nonnegative finite offset."); return
        }
        player.stop(); lines = emptyList(); seekReady = false; firstA = false; transitionAt.set(-1L)
        requestAt = SystemClock.elapsedRealtime()
        player.setMediaItems(listOf(MediaItem.fromUri(a), MediaItem.fromUri(b)))
        seekAt = SystemClock.elapsedRealtime(); player.seekTo(0, (seconds * 1000).toLong())
        player.prepare(); player.play()
    }
    override fun onStop() { player.pause(); super.onStop() }
    override fun onDestroy() { player.release(); super.onDestroy() }
}
