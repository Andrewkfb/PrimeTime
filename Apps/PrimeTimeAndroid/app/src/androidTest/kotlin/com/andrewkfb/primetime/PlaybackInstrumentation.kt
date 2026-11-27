@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.app.Activity
import android.app.Instrumentation
import android.content.Intent
import android.view.KeyEvent
import android.view.WindowManager
import android.os.Bundle
import androidx.media3.common.Player
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.TrackGroup
import androidx.media3.common.Tracks
import androidx.media3.exoplayer.ExoPlayer
import com.andrewkfb.primetime.core.*
import kotlinx.coroutines.*
import java.util.concurrent.atomic.AtomicReference
import kotlin.time.Duration.Companion.milliseconds
import kotlin.time.Duration.Companion.seconds

/** First-party device test runner: real Media3 + fixture HTTP, with no additional test framework. */
class PlaybackInstrumentation : Instrumentation() {
    private lateinit var arguments: Bundle
    override fun onCreate(arguments: Bundle?) { super.onCreate(arguments); this.arguments = arguments ?: Bundle(); start() }
    override fun onStart() {
        if (arguments.getString("mode") == "tracks") { trackChoices(); return }
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        var controller: PlaybackController? = null
        val passed = mutableListOf<String>()
        try {
            val client = APIClient(APIClient.serverAddress(arguments.getString("base") ?: "127.0.0.1:8092"))
            val channels = runBlocking { client.channels() }
            controller = main { PlaybackController(targetContext, scope) }
            val playback = controller
            main { playback.tune(channels.channels.first { it.number == 101 }, client) }
            until("live tune", 20_000) { playback.player.playbackState == Player.STATE_READY && playback.player.isPlaying }
            val first = main { playback.current!!.id }
            check(main { playback.player.mediaItemCount >= 2 }) { "Next airing was not queued" }
            until("queued handoff", 15_000) { playback.current?.id != first && playback.player.isPlaying }
            passed += "Live tune and queued Media3 handoff"

            main { playback.togglePause() }
            val paused = main { playback.position }
            Thread.sleep(1_500)
            check(main { playback.position == paused && !playback.player.playWhenReady }) { "Pause moved the schedule position" }
            main { playback.returnToLive() }
            until("return to live", 15_000) { playback.player.isPlaying && playback.behindMs < 3_500 }
            passed += "Pause and Return to Live"

            main { playback.tune(channels.channels.first { it.number == 102 }, client) }
            until("fallback loop", 30_000) { playback.current?.loop == true && playback.player.isPlaying }
            val loopID = main { playback.current!!.id }
            check(main { playback.player.duration in 1_800..2_200 }) { "Fallback was not clipped to its two-second source interval" }
            main { playback.togglePause() }
            val loopPosition = main { playback.position }
            Thread.sleep(2_500)
            check(main { playback.position == loopPosition }) { "Fallback clock advanced during pause" }
            main { playback.togglePause() }
            until("final fallback cut", 16_000) { playback.current?.id != loopID && playback.player.isPlaying }
            passed += "Clipped fallback loop, long pause and final scheduled cut"

            val demand = LibraryItem(100, "video", "Fixture video 1")
            runBlocking { main { scope.async { playback.startDemand(demand, client, TVSettings(), null, beginning = true) } }.await() }
            until("on-demand", 15_000) { playback.onDemand != null && playback.player.isPlaying }
            main { playback.togglePause() }
            check(main { playback.paused }) { "On-demand did not pause" }
            main { playback.startOver() }
            until("on-demand Start Over", 5_000) { !playback.paused && playback.player.isPlaying && playback.player.currentPosition < 2_000 }
            passed += "On-demand start, pause and Start Over"
            main { playback.stop() }
            Thread.sleep(500) // Allow the stopped report to reach the disposable fixture.

            val activity = startActivitySync(Intent(targetContext, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) as MainActivity
            val model = main { activity.model }
            main { model.address = client.base.toString(); model.connect() }
            until("app connection", 20_000) { model.channels.channels.size == 56 && !model.connecting }
            main { model.tune(model.channels.channels.first { it.number == 101 }); model.navigate(Screen.GUIDE) }
            until("guide", 5_000) { model.screen == Screen.GUIDE }
            sendKeyDownUpSync(KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE)
            until("guide media-key keypad", 5_000) { model.keypad }
            val channelID = main { model.playback.channel?.id }
            sendKeyDownUpSync(KeyEvent.KEYCODE_DPAD_DOWN)
            check(main { model.keypad && model.playback.channel?.id == channelID }) { "Keypad leaked a D-pad channel change" }
            sendKeyDownUpSync(KeyEvent.KEYCODE_BACK)
            until("keypad Back", 5_000) { !model.keypad && model.screen == Screen.GUIDE }
            passed += "Actual Activity media-key routing, keypad focus and Back"

            val down = android.os.SystemClock.uptimeMillis()
            sendKeySync(KeyEvent(down, down, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_DOWN, 0))
            Thread.sleep(2_300)
            sendKeySync(KeyEvent(down, android.os.SystemClock.uptimeMillis(), KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_DOWN, 0))
            until("guide hold-to-jump", 5_000) { model.guideJump > 0 }
            passed += "Remote key-down/release hold-to-jump"
            until("focused guide preview", 5_000) { model.guideSelection != null }
            val selected = main { model.guideSelection!!.first }
            val beforeFavorite = main { model.channels.channels.first { it.id == selected.id }.favorite }
            val beforeTune = main { model.playback.channel?.id }
            val selectDown = android.os.SystemClock.uptimeMillis()
            sendKeySync(KeyEvent(selectDown, selectDown, KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_CENTER, 0))
            Thread.sleep(1_000)
            // TV Material recognizes the first native key repeat as a long click.
            sendKeySync(KeyEvent(selectDown, android.os.SystemClock.uptimeMillis(), KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_CENTER, 1))
            sendKeySync(KeyEvent(selectDown, android.os.SystemClock.uptimeMillis(), KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_CENTER, 0))
            until("guide hold-Select favorite", 5_000) { model.channels.channels.first { it.id == selected.id }.favorite != beforeFavorite }
            check(main { model.screen == Screen.GUIDE && model.playback.channel?.id == beforeTune }) { "Hold-Select also tuned the channel" }
            passed += "Guide preview and hold-Select favorite without tuning"

            main { model.tune(channels.channels.first { it.number == 101 }) }
            until("live playback before sleep timer", 15_000) { model.playback.player.isPlaying }
            main {
                model.setSleepTimer(150.milliseconds)
                model.setSleepTimer(5.seconds)
            }
            Thread.sleep(350)
            check(main { model.sleepTimerActive && model.screen == Screen.LIVE }) { "Replaced sleep timer still fired" }
            main { model.setSleepTimer(null); model.setSleepTimer(150.milliseconds); model.setSleepTimer(null) }
            Thread.sleep(350)
            check(main { !model.sleepTimerActive && model.screen == Screen.LIVE }) { "Canceled sleep timer still fired" }
            main { model.setSleepTimer(150.milliseconds); model.navigate(Screen.GUIDE) }
            until("sleep elapsed while in guide", 5_000) {
                model.screen == Screen.SLEEPING && model.playback.player.mediaItemCount == 0 &&
                    activity.window.attributes.flags and WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON == 0
            }
            main { model.background(); model.foreground() }
            check(main { model.screen == Screen.SLEEPING && !model.playback.player.isPlaying }) { "Foreground resumed sleeping playback" }
            sendKeyDownUpSync(KeyEvent.KEYCODE_BACK)
            until("open guide after sleep", 5_000) { model.screen == Screen.GUIDE && model.playback.channel == null }
            passed += "Sleep timer replaces, cancels and stops playback with screen timeout restored"

            main { model.tune(channels.channels.first { it.number == 101 }) }
            until("scheduled program available for sleep", 15_000) { model.canSleepAtProgramEnd }
            main {
                model.setSleepTimerAtProgramEnd()
                model.tune(channels.channels.first { it.number == 103 })
            }
            until("new channel armed for sleep", 15_000) { model.playback.player.isPlaying && model.playback.current?.channelID == 3 }
            check(main { model.sleepAtProgramEnd && model.playback.player.mediaItemCount == 1 }) { "Program end timer queued a successor on the new channel" }
            until("sleep at live program end", 15_000) { model.screen == Screen.SLEEPING && model.playback.player.mediaItemCount == 0 }
            main { model.play(demand, beginning = true) }
            until("on-demand before program end sleep", 15_000) { model.screen == Screen.DEMAND && model.playback.player.isPlaying }
            main { model.setSleepTimerAtProgramEnd() }
            until("sleep at on-demand program end", 15_000) { model.screen == Screen.SLEEPING && model.playback.player.mediaItemCount == 0 }
            passed += "Program end sleep follows channel changes and stops on-demand playback"
            main { activity.finish() }
            finish(Activity.RESULT_OK, Bundle().apply {
                putString("stream", "PASS (${passed.size}):\n" + passed.joinToString("\n"))
                putInt("passed", passed.size)
            })
        } catch (failure: Throwable) {
            finish(Activity.RESULT_CANCELED, Bundle().apply {
                putString("stream", "FAIL after ${passed.size} checks: ${failure.javaClass.simpleName}: ${failure.message}")
                putInt("passed", passed.size)
            })
        } finally {
            controller?.let { main { it.release() } }
            scope.cancel()
        }
    }
    /** No HTTP fixture needed: verify the actual Media3 adapter with supported synthetic tracks. */
    private fun trackChoices() {
        try {
            main {
                val preferences = targetContext.getSharedPreferences("primetime", 0)
                val savedAudio = preferences.getString("audioLanguage", null)
                val savedSubtitles = preferences.getString("subtitleLanguage", null)
                preferences.edit().remove("audioLanguage").remove("subtitleLanguage").commit()
                val player = ExoPlayer.Builder(targetContext).build()
                try {
                    val choices = PlaybackTracks(targetContext, player)
                    fun group(id: String, language: String?, audio: Boolean, forced: Boolean = false) = TrackGroup(id,
                        Format.Builder().setId(id).setLanguage(language).setSampleMimeType(if (audio) "audio/mp4a-latm" else "application/ttml+xml")
                            .setSelectionFlags(if (forced) C.SELECTION_FLAG_FORCED else C.SELECTION_FLAG_DEFAULT).build())
                    fun expose(vararg groups: TrackGroup) = choices.refresh(Tracks(groups.map {
                        Tracks.Group(it, false, IntArray(it.length) { C.FORMAT_HANDLED }, BooleanArray(it.length))
                    }))
                    val english = group("english", "en", true); val french = group("french", "fr", true)
                    val full = group("full", "en", false); val forced = group("forced", "en", false, true)
                    expose(english, french, full, forced)
                    choices.choose(choices.audio[1], audio = true)
                    check(player.trackSelectionParameters.overrides[french]?.trackIndices == listOf(0)) { "Manual audio not selected" }
                    val newFrench = group("new-french", "fra", true); val newEnglish = group("new-english", "en", true)
                    expose(newFrench, newEnglish, full, forced)
                    check(player.trackSelectionParameters.overrides[newFrench]?.trackIndices == listOf(0)) { "Language lost on reordered/retagged asset" }
                    expose(newEnglish, full, forced)
                    check(player.trackSelectionParameters.overrides.keys.none { it.type == C.TRACK_TYPE_AUDIO }) { "Missing language did not fall back to device" }
                    choices.choose(null, audio = false, off = true)
                    val off = player.trackSelectionParameters
                    check(C.TRACK_TYPE_TEXT !in off.disabledTrackTypes && off.overrides[full]?.trackIndices?.isEmpty() == true && forced !in off.overrides) { "Off did not preserve forced-only selection" }
                    check(off.ignoredTextSelectionFlags == C.SELECTION_FLAG_DEFAULT && !off.selectUndeterminedTextLanguage) { "Optional subtitles could still auto-select" }
                    val untagged = group("unknown", null, true)
                    expose(untagged)
                    choices.choose(choices.audio.first(), audio = true)
                    check(player.trackSelectionParameters.overrides[untagged]?.trackIndices == listOf(0)) { "Untagged current choice failed" }
                    expose(newEnglish)
                    check(player.trackSelectionParameters.overrides.keys.none { it.type == C.TRACK_TYPE_AUDIO }) { "Untagged choice leaked to another asset" }
                    choices.choose(null, audio = true); choices.choose(null, audio = false)
                    check(choices.audioPreference == null && choices.subtitlePreference == null) { "Device reset failed" }
                    expose()
                    check(choices.audio.isEmpty() && choices.subtitles.isEmpty()) { "Stale options survived empty tracks" }
                } finally {
                    player.release()
                    preferences.edit().putString("audioLanguage", savedAudio).putString("subtitleLanguage", savedSubtitles).commit()
                }
            }
            finish(Activity.RESULT_OK, Bundle().apply { putString("stream", "PASS: Media3 manual choice, language handoff/fallback, forced-only off, untagged choice, reset and empty tracks"); putInt("passed", 1) })
        } catch (failure: Throwable) {
            finish(Activity.RESULT_CANCELED, Bundle().apply { putString("stream", "FAIL: ${failure.javaClass.simpleName}: ${failure.message}"); putInt("passed", 0) })
        }
    }
    private fun until(label: String, timeout: Long, condition: () -> Boolean) {
        val end = android.os.SystemClock.elapsedRealtime() + timeout
        while (android.os.SystemClock.elapsedRealtime() < end) { if (main(condition)) return; Thread.sleep(100) }
        error("Timed out: $label")
    }
    private fun <T> main(block: () -> T): T {
        val result = AtomicReference<Result<T>>()
        runOnMainSync { result.set(runCatching(block)) }
        return result.get().getOrThrow()
    }
}
