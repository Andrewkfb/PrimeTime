@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.content.Context
import android.net.Uri
import androidx.compose.runtime.*
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import com.andrewkfb.primetime.core.*
import kotlinx.coroutines.*
import java.io.File
import java.net.HttpURLConnection

/** Cache only the selected short media clip. Provider URLs and credentials are never persisted. */
class ChannelTransition(private val context: Context, private val scope: CoroutineScope) {
    val player = ExoPlayer.Builder(context).build()
    var visible by mutableStateOf(false); private set
    var usesClip by mutableStateOf(false); private set
    private var selected: String? = null
    private var file: File? = null
    private var clipDuration = 0L
    private var download: Job? = null
    private var overlay: Job? = null
    fun configure(client: APIClient, settings: TVSettings) {
        val id = settings.transitionClipItemID
        val key = id?.let { "${client.base}|$it" }
        if (key == selected) return
        selected = key; file = null; download?.cancel()
        if (id == null) return
        download = scope.launch {
            try {
                val detail = client.detail(LibraryItem(id, "video", "Transition"))
                val duration = (detail.item.runtimeTicks ?: 0) / 10_000
                val stream = detail.streamURL ?: return@launch
                if (duration !in 1..3000) return@launch
                val suffix = java.security.MessageDigest.getInstance("SHA-256").digest(key!!.toByteArray()).take(8).joinToString("") { "%02x".format(it) }
                val target = File(context.cacheDir, "transition-$suffix.mp4")
                withContext(Dispatchers.IO) {
                    if (!target.exists()) {
                        val temporary = File(context.cacheDir, "transition-$suffix.part")
                        try {
                            val connection = java.net.URL(client.url(stream)).openConnection() as HttpURLConnection
                            try {
                                connection.instanceFollowRedirects = false; connection.connectTimeout = 8_000; connection.readTimeout = 15_000
                                check(connection.responseCode in 200..299)
                                connection.inputStream.use { input -> temporary.outputStream().use { output ->
                                    val buffer = ByteArray(16_384); var total = 0
                                    while (true) { val count = input.read(buffer); if (count < 0) break; total += count; check(total <= 25 * 1024 * 1024); output.write(buffer, 0, count) }
                                } }
                                check(temporary.renameTo(target))
                            } finally { connection.disconnect() }
                        } finally { temporary.delete() }
                    }
                }
                if (selected == key) { file = target; clipDuration = duration }
            } catch (_: Exception) { /* Static is available if the selected clip cannot be cached. */ }
        }
    }
    fun show(settings: TVSettings, reduceMotion: Boolean, ready: () -> Boolean) {
        overlay?.cancel(); player.stop(); visible = false
        if (reduceMotion || settings.transition == "none") return
        usesClip = settings.transition == "clip" && file?.exists() == true
        visible = true
        if (usesClip) {
            player.volume = if (settings.transitionSound) 1f else 0f
            player.repeatMode = Player.REPEAT_MODE_ONE
            player.setMediaItem(MediaItem.fromUri(Uri.fromFile(file!!))); player.prepare(); player.play()
        }
        overlay = scope.launch {
            val minimum = if (usesClip) clipDuration else 250L
            delay(minimum)
            var elapsed = minimum
            while (settings.transitionWaitForReady && !ready() && elapsed < 4000) { delay(100); elapsed += 100 }
            visible = false; player.stop()
        }
    }
    fun hide() { overlay?.cancel(); visible = false; player.stop() }
    fun release() { download?.cancel(); hide(); player.release() }
}
