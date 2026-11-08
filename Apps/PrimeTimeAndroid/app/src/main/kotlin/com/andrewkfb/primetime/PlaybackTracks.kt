@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.content.Context
import androidx.compose.runtime.*
import androidx.media3.common.*
import com.andrewkfb.primetime.core.MediaLanguage
import java.util.Locale

/** Preferences are local to the TV. Exact overrides last only until the next media item. */
class PlaybackTracks(context: Context, private val player: Player) {
    data class Option(val group: TrackGroup, val index: Int, val title: String, val language: String?, val selected: Boolean)
    private val preferences = context.getSharedPreferences("primetime", 0)
    private val device = TrackSelectionParameters.Builder(context)
        .setPreferredTextLanguageAndRoleFlagsToCaptioningManagerSettings(context).build()
    var audio by mutableStateOf<List<Option>>(emptyList()); private set
    var subtitles by mutableStateOf<List<Option>>(emptyList()); private set
    var audioPreference by mutableStateOf(preferences.getString("audioLanguage", null)); private set
    var subtitlePreference by mutableStateOf(preferences.getString("subtitleLanguage", null)); private set
    private var exactAudio: TrackSelectionOverride? = null
    private var exactSubtitle: TrackSelectionOverride? = null

    init {
        player.addListener(object : Player.Listener {
            override fun onTracksChanged(tracks: Tracks) { refresh(tracks) }
            override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                exactAudio = null; exactSubtitle = null
                // Discard asset-local groups before applying this TV's language to the next file.
                audio = emptyList(); subtitles = emptyList()
                apply(emptyList(), emptyList())
            }
        })
    }

    fun refresh(tracks: Tracks = player.currentTracks) {
        fun options(type: Int): List<Option> = tracks.groups.filter { it.type == type }.flatMap { group ->
            (0 until group.length).filter { group.isTrackSupported(it) }.map { index ->
                val format = group.getTrackFormat(index)
                val language = format.language
                val name = language?.let { Locale.forLanguageTag(it).getDisplayName(Locale.getDefault()) }?.takeIf { it.isNotBlank() } ?: "Track ${index + 1}"
                val details = listOfNotNull(format.label?.takeUnless { it == name },
                    format.channelCount.takeIf { it > 0 }?.let { "$it ch" },
                    "Forced".takeIf { format.selectionFlags and C.SELECTION_FLAG_FORCED != 0 },
                    "CC / SDH".takeIf { format.roleFlags and (C.ROLE_FLAG_CAPTION or C.ROLE_FLAG_DESCRIBES_MUSIC_AND_SOUND) != 0 })
                Option(group.mediaTrackGroup, index, (listOf(name) + details).joinToString(" · "), language, group.isTrackSelected(index))
            }
        }
        audio = options(C.TRACK_TYPE_AUDIO); subtitles = options(C.TRACK_TYPE_TEXT)
        apply(audio, subtitles)
    }

    fun choose(option: Option?, audio: Boolean, off: Boolean = false) {
        val available = if (audio) this.audio else subtitles
        if (option != null && available.none { it.group === option.group && it.index == option.index }) return
        val value = if (off) "off" else option?.language?.takeUnless { it == "und" || it == "zxx" }
        preferences.edit().putString(if (audio) "audioLanguage" else "subtitleLanguage", value).apply()
        val exact = option?.let { TrackSelectionOverride(it.group, it.index) }
        if (audio) { audioPreference = value; exactAudio = exact }
        else { subtitlePreference = value; exactSubtitle = exact }
        apply(this.audio, subtitles)
    }

    private fun apply(audio: List<Option>, text: List<Option>) {
        val builder = player.trackSelectionParameters.buildUpon()
            .clearOverridesOfType(C.TRACK_TYPE_AUDIO).clearOverridesOfType(C.TRACK_TYPE_TEXT)
            .setTrackTypeDisabled(C.TRACK_TYPE_AUDIO, false).setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false)
            .setPreferredAudioLanguages(*device.preferredAudioLanguages.toTypedArray())
            .setPreferredTextLanguages(*device.preferredTextLanguages.toTypedArray())
            .setPreferredTextRoleFlags(device.preferredTextRoleFlags)
            .setIgnoredTextSelectionFlags(device.ignoredTextSelectionFlags)
            .setSelectUndeterminedTextLanguage(device.selectUndeterminedTextLanguage)
        fun select(options: List<Option>, preference: String?, exact: TrackSelectionOverride?) {
            if (exact != null && options.any { it.group == exact.mediaTrackGroup }) builder.setOverrideForType(exact)
            else MediaLanguage.preferredIndex(preference, options.map { it.language })?.let { index ->
                val option = options[index]
                builder.setOverrideForType(TrackSelectionOverride(option.group, option.index))
            }
        }
        select(audio, audioPreference, exactAudio)
        if (subtitlePreference == "off") {
            // Ignore full-subtitle defaults, preserving forced narrative tied to audio language.
            builder.setPreferredTextLanguages().setPreferredTextRoleFlags(0)
                .setIgnoredTextSelectionFlags(C.SELECTION_FLAG_DEFAULT).setSelectUndeterminedTextLanguage(false)
            for (group in text.map { it.group }.distinct()) {
                if ((0 until group.length).none { group.getFormat(it).selectionFlags and C.SELECTION_FLAG_FORCED != 0 }) {
                    builder.addOverride(TrackSelectionOverride(group, emptyList<Int>()))
                }
            }
        } else select(text, subtitlePreference, exactSubtitle)
        val changed = builder.build()
        if (changed != player.trackSelectionParameters) player.trackSelectionParameters = changed
    }
}
