@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.*
import androidx.compose.ui.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.ui.PlayerView
import androidx.tv.material3.*
import com.andrewkfb.primetime.core.*
import kotlinx.coroutines.*
import java.net.HttpURLConnection
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.max
import kotlin.time.Duration.Companion.minutes

private val ink = Color(0xFF101923)
private val panel = Color(0xEE192634)
private val gold = Color(0xFFEAC16B)
private val muted = Color(0xFFA7B4C5)
private fun time(ms: Long) = SimpleDateFormat("h:mm a", Locale.getDefault()).format(Date(ms))

@Composable fun PrimeTime(model: AppModel) {
    MaterialTheme(colorScheme = darkColorScheme(primary = gold, background = ink, surface = panel)) {
        CompositionLocalProvider(androidx.tv.material3.LocalContentColor provides Color.White) {
        Box(Modifier.fillMaxSize().background(ink).onPreviewKeyEvent { model.key(it.nativeKeyEvent) }) {
            if (model.api != null && model.screen != Screen.SLEEPING) AndroidView(factory = { PlayerView(it).apply { useController = false; player = model.playback.player } },
                update = { it.player = model.playback.player }, modifier = Modifier.fillMaxSize())
            when (model.screen) {
                Screen.CONNECT -> Connect(model)
                Screen.LIVE, Screen.DEMAND -> PlayerOverlay(model)
                Screen.GUIDE -> GuidePage(model)
                Screen.LIBRARY -> LibraryPage(model)
                Screen.DETAIL -> DetailPage(model)
                Screen.SETTINGS -> SettingsPage(model)
                Screen.SLEEPING -> Box(Modifier.fillMaxSize().background(Color.Black), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(16.dp)) {
                        Text("Sleep timer ended", color = muted, fontSize = 22.sp)
                        Action("Open Guide", autoFocus = true) { model.navigate(Screen.GUIDE) }
                    }
                }
            }
            if (model.keypad) Keypad(model)
            if (model.tracksPicker) TracksPicker(model)
            if (model.sleepTimerPicker) SleepTimerPicker(model)
            model.error?.takeUnless { model.screen == Screen.SLEEPING }?.let { message ->
                Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = .7f)), contentAlignment = Alignment.Center) {
                    Column(Modifier.width(500.dp).background(panel, RoundedCornerShape(16.dp)).padding(30.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
                        Text(message); Action("Dismiss", autoFocus = true) { model.error = null }
                    }
                }
                BackHandler { model.error = null }
            }
        }
        }
    }
}

@Composable private fun Action(label: String, modifier: Modifier = Modifier, autoFocus: Boolean = false, enabled: Boolean = true, onLongClick: (() -> Unit)? = null, onClick: () -> Unit) {
    val focus = remember { FocusRequester() }
    Button(onClick = onClick, onLongClick = onLongClick, enabled = enabled, modifier = modifier.focusRequester(focus), colors = ButtonDefaults.colors(containerColor = Color(0xFF293B50), focusedContainerColor = gold, focusedContentColor = ink)) {
        Text(label, fontSize = 14.sp)
    }
    if (autoFocus) LaunchedEffect(Unit) { focus.requestFocus() }
}

@Composable private fun Connect(model: AppModel) {
    val context = androidx.compose.ui.platform.LocalContext.current
    val discovery = remember { ServerDiscovery(context.applicationContext) }
    DisposableEffect(discovery) { discovery.start(); onDispose { discovery.stop() } }
    val connectFocus = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    Column(Modifier.fillMaxSize().padding(64.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
        Text("PrimeTime", fontSize = 44.sp, color = gold, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(14.dp)); Text("Your channels, on your TV", color = muted)
        Spacer(Modifier.height(28.dp))
        OutlinedTextField(value = model.address, onValueChange = { model.address = it }, singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { keyboard?.hide(); if (!model.connecting) model.connect() }),
            label = { androidx.compose.material3.Text("Server address · 192.168.1.20:8090") },
            colors = androidx.compose.material3.OutlinedTextFieldDefaults.colors(focusedTextColor = Color.White, unfocusedTextColor = Color.White, focusedLabelColor = gold, unfocusedLabelColor = muted, focusedBorderColor = gold, unfocusedBorderColor = muted), modifier = Modifier.width(520.dp).onPreviewKeyEvent {
                if (it.nativeKeyEvent.keyCode == android.view.KeyEvent.KEYCODE_DPAD_DOWN && it.nativeKeyEvent.action == android.view.KeyEvent.ACTION_DOWN) {
                    keyboard?.hide(); connectFocus.requestFocus(); true
                } else false
            })
        Text(discovery.message, color = muted)
        LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            items(discovery.servers, key = { it.address }) { server ->
                Action(server.name) { if (!model.connecting) { model.address = server.address; model.connect() } }
            }
        }
        Spacer(Modifier.height(20.dp)); Action(if (model.connecting) "Connecting…" else "Connect", Modifier.focusRequester(connectFocus), autoFocus = true) { if (!model.connecting) model.connect() }
    }
}

@Composable private fun Navigation(model: AppModel) {
    Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("PrimeTime", fontSize = 27.sp, color = gold, fontWeight = FontWeight.Bold, modifier = Modifier.padding(end = 12.dp))
        Action("Guide") { model.navigate(Screen.GUIDE) }; Action("Library") { model.navigate(Screen.LIBRARY) }; Action("Settings") { model.navigate(Screen.SETTINGS) }
        Spacer(Modifier.weight(1f))
        model.playback.channel?.let { Action("Back to ${it.number}") { model.navigate(Screen.LIVE) } }
    }
}

@Composable private fun PlayerOverlay(model: AppModel) {
    val playback = model.playback
    val demand = model.screen == Screen.DEMAND
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) { while (isActive) { delay(1000); now = System.currentTimeMillis() } }
    val focus = remember { FocusRequester() }
    Box(Modifier.fillMaxSize().focusRequester(focus).focusable()) {
        LaunchedEffect(model.screen, model.banner) { if (!model.banner) focus.requestFocus() }
        if (!demand) playback.channel?.let { channel ->
            Row(Modifier.align(Alignment.TopEnd).padding(26.dp).background(Color.Black.copy(alpha = .4f), RoundedCornerShape(8.dp)).padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
                ChannelLogo(channel, model.api, 42.dp)
                Text(" ${channel.number}", color = Color.White.copy(alpha = .65f))
            }
        }
        playback.message?.let { message ->
            Text(message, Modifier.align(Alignment.Center).background(panel, RoundedCornerShape(12.dp)).padding(24.dp), fontSize = 24.sp)
        }
        if (model.transition.visible) {
            if (model.transition.usesClip) AndroidView(factory = { PlayerView(it).apply { useController = false; player = model.transition.player } }, modifier = Modifier.fillMaxSize())
            else StaticTransition()
        }
        if (playback.behindMs > 3_000 && !demand || playback.paused) {
            Action(if (demand) "${if (playback.paused) "Paused" else "Playing"}" else "Return to Live · ${playback.behindMs / 1000}s", Modifier.align(Alignment.TopStart).padding(26.dp)) {
                if (demand) playback.togglePause() else playback.returnToLive()
            }
        }
        if (model.banner || demand) {
            Column(Modifier.align(Alignment.BottomCenter).fillMaxWidth().background(panel).padding(horizontal = 40.dp, vertical = 22.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(if (demand) playback.onDemand?.item?.title ?: "Up next" else "${playback.channel?.number ?: ""}  ${playback.channel?.name ?: ""}", color = gold, fontSize = 18.sp)
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(if (demand) playback.onDemand?.item?.subtitle ?: "" else playback.current?.title ?: "Off air", fontSize = 28.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                    Text(time(now), color = muted, fontSize = 18.sp)
                }
                if (demand) Text("${playback.elapsedMs / 60_000}:${(playback.elapsedMs / 1000 % 60).toString().padStart(2, '0')}  /  ${playback.durationMs / 60_000} min", color = muted)
                else playback.current?.let {
                    Text(listOfNotNull(it.subtitle, it.year?.toString(), it.officialRating).joinToString(" · "), color = muted)
                    Text(if (it.isLive) "LIVE" else "${time(it.startMs)} – ${time(it.endMs)}${if (playback.watchingFromStart()) " · Watching from start" else ""} · Up next: ${playback.nextAiring()?.title ?: "Off air"}", color = muted)
                    if (!it.isLive) ProgressBar((playback.position - it.startMs).toFloat() / (it.endMs - it.startMs).coerceAtLeast(1))
                }
                LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) { item { Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Action(if (playback.paused) "Play" else "Pause", autoFocus = true) { playback.togglePause(); model.pinBanner() }
                    Action(if (model.sleepTimerActive) "Sleep Timer · On" else "Sleep Timer") {
                        model.pinBanner(); model.sleepTimerPicker = true
                    }
                    Action("−10 s") { playback.skip(-10); model.pinBanner() }; Action("+30 s") { playback.skip(30); model.pinBanner() }
                    if (playback.current?.isLive != true) Action("Start Over") { playback.startOver() }
                    Action("Audio / Subtitles") { model.pinBanner(); model.tracksPicker = true; playback.tracks.refresh() }
                    if (!demand) {
                        Action("Live") { playback.returnToLive() }; Action("123") { model.keypad = true }
                        Action("Last channel") { model.previousChannel() }
                        playback.channel?.let { channel -> Action(if (channel.favorite) "★ Favorite" else "☆ Favorite") { model.favorite(channel) } }
                        Action("Guide") { model.navigate(Screen.GUIDE) }
                    } else Action("Back") { model.back() }
                } } }
            }
        }
        if (playback.nextPrompt) Column(Modifier.align(Alignment.Center).background(panel, RoundedCornerShape(16.dp)).padding(28.dp), verticalArrangement = Arrangement.spacedBy(15.dp)) {
            Text("Up next · ${playback.nextTitle() ?: "Next item"}", fontSize = 24.sp)
            Action("Play next", autoFocus = true) { model.playNext() }; Action("Back to Library") { model.back() }
        }
    }
}

@Composable private fun SleepTimerPicker(model: AppModel) {
    androidx.compose.ui.window.Dialog(onDismissRequest = { model.sleepTimerPicker = false },
        properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.background(panel, RoundedCornerShape(16.dp)).padding(28.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Text("Sleep Timer", fontSize = 28.sp, color = gold)
            val end = model.sleepTimerEndsAt
            if (end != null) Text("Playback stops at ${time(end)}", color = muted)
            else if (model.sleepAtProgramEnd) Text("Playback stops when the current program ends", color = muted)
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                for (minutes in listOf(15, 30, 60, 90)) {
                    Action("$minutes min", autoFocus = minutes == 15) { model.setSleepTimer(minutes.minutes) }
                }
            }
            Action("End of Current Program", enabled = model.canSleepAtProgramEnd) { model.setSleepTimerAtProgramEnd() }
            if (!model.canSleepAtProgramEnd && !model.sleepAtProgramEnd) {
                Text("Available during a scheduled program or on-demand title", color = muted)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                if (model.sleepTimerActive) Action("Turn Off") { model.setSleepTimer(null) }
                Action("Done") { model.sleepTimerPicker = false }
            }
        }
    }
}

@Composable private fun TracksPicker(model: AppModel) {
    val tracks = model.playback.tracks
    androidx.compose.ui.window.Dialog(onDismissRequest = { model.tracksPicker = false },
        properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
        LazyColumn(Modifier.width(660.dp).heightIn(max = 480.dp).background(panel, RoundedCornerShape(16.dp)).padding(28.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            item { Text("Audio and Subtitles", fontSize = 28.sp, color = gold) }
            item { Text("Audio", fontSize = 20.sp) }
            item { Action((if (tracks.audioPreference == null) "✓ " else "") + "Device preferences", autoFocus = true) { tracks.choose(null, audio = true) } }
            items(tracks.audio) { option -> Action((if (option.selected) "✓ " else "") + option.title) { tracks.choose(option, audio = true) } }
            if (tracks.audio.isEmpty()) item { Text("No selectable audio tracks", color = muted) }
            item { Text("Subtitles and captions", fontSize = 20.sp) }
            item { Action((if (tracks.subtitlePreference == null) "✓ " else "") + "Device preferences") { tracks.choose(null, audio = false) } }
            item { Action((if (tracks.subtitlePreference == "off") "✓ " else "") + "Optional subtitles off") { tracks.choose(null, audio = false, off = true) } }
            items(tracks.subtitles) { option -> Action((if (option.selected) "✓ " else "") + option.title) { tracks.choose(option, audio = false) } }
            if (tracks.subtitles.isEmpty()) item { Text("No selectable subtitle tracks", color = muted) }
            item { Text("Language choices stay on this TV and apply to the next item when available. Otherwise, device preferences apply. Forced subtitles may still appear.", color = muted) }
            item { Action("Done") { model.tracksPicker = false } }
        }
    }
}

@Composable private fun GuidePage(model: AppModel) {
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val channels = model.filteredChannels
    val requesters = remember { mutableMapOf<Int, FocusRequester>() }
    Column(Modifier.fillMaxSize().background(ink.copy(alpha = .93f)).padding(36.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Navigation(model)
        LazyRow(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            item { Action("${if (model.filter == -1) "● " else ""}All (${model.channels.channels.size})", autoFocus = true) { model.filter(-1) } }
            item { Action("${if (model.filter == -2) "● " else ""}Favorites (${model.channels.channels.count { it.favorite }})") { model.filter(-2) } }
            items(model.channels.groups, key = { it.id }) { group -> Action("${if (model.filter == group.id) "● " else ""}${group.name} (${group.channelCount})") { model.filter(group.id) } }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Action("Earlier") { model.pageGuide(-1) }; Text("${time(model.guideFrom)} – ${time(model.guideFrom + model.settings.guideWindowMinutes * 60_000L)}", color = muted)
            Action("Later") { model.pageGuide(1) }; Action("Now") { model.guideFrom = AppModel.halfHour(); model.refreshGuide() }
            Spacer(Modifier.weight(1f)); Text(if (model.holdHint) "Keep holding to jump…" else "Hold Select: favorite · Play/Pause: keypad", color = muted, fontSize = 13.sp)
        }
        model.guideSelection?.let { (selectedChannel, selected) ->
            val channel = model.channels.channels.firstOrNull { it.id == selectedChannel.id } ?: selectedChannel
            val airing = model.guideRows[channel.id]?.airings?.firstOrNull { it.id == selected?.id } ?: selected
            Column(Modifier.fillMaxWidth().height(100.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Text("${channel.number} ${channel.name}${if (channel.favorite) " ★" else ""} · ${airing?.title ?: "Off air"}", fontSize = 21.sp)
                airing?.let {
                    Text(listOfNotNull(it.subtitle, it.year?.toString(), it.officialRating, "${time(it.startMs)} – ${time(it.endMs)}").joinToString(" · "), color = muted)
                    it.overview?.let { overview -> Text(overview, color = muted, maxLines = 2, fontSize = 13.sp) }
                }
            }
        }
        if (channels.isEmpty()) Text("No channels in this filter. Add favorites or channels in the web admin.", color = muted)
        LazyColumn(state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            itemsIndexed(channels, key = { _, channel -> channel.id }) { _, channel ->
                val index = model.channels.channels.indexOfFirst { it.id == channel.id }
                LaunchedEffect(channel.id, model.guideFrom, model.guideRows.isEmpty()) { model.loadGuidePage(index / 20) }
                val requester = requesters.getOrPut(channel.id) { FocusRequester() }
                Row(Modifier.fillMaxWidth().height(80.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Action("${if (channel.favorite) "★ " else ""}${channel.number} ${channel.name}", Modifier.width(190.dp).focusRequester(requester).onFocusChanged {
                        if (it.isFocused) model.guideSelection = channel to model.guideRows[channel.id]?.airings?.firstOrNull { airing -> airing.endMs > model.guideFrom }
                    }, onLongClick = { model.favorite(channel) }) { model.tune(channel) }
                    val row = model.guideRows[channel.id]
                    if (row == null) Text("Loading…", color = muted)
                    else BoxWithConstraints(Modifier.weight(1f).fillMaxHeight()) {
                        val from = model.guideFrom; val to = from + model.settings.guideWindowMinutes * 60_000L
                        row.airings.filter { it.endMs > from && it.startMs < to }.forEach { airing ->
                            val left = (maxOf(airing.startMs, from) - from).toFloat() / (to - from)
                            val width = (minOf(airing.endMs, to) - maxOf(airing.startMs, from)).toFloat() / (to - from)
                            Button(onClick = { model.tune(channel) }, onLongClick = { model.favorite(channel) }, modifier = Modifier.offset(x = maxWidth * left).width((maxWidth * width - 4.dp).coerceAtLeast(8.dp)).fillMaxHeight().onFocusChanged { if (it.isFocused) model.guideSelection = channel to airing },
                                colors = ButtonDefaults.colors(containerColor = Color(0xFF243448), focusedContainerColor = gold, focusedContentColor = ink)) {
                                Column { Text(if (airing.isLive) "LIVE · ${airing.title}" else airing.guideTitle ?: airing.title, maxLines = 2, fontSize = 14.sp)
                                    Text(time(airing.startMs), fontSize = 11.sp) }
                            }
                        }
                    }
                }
            }
        }
    }
    LaunchedEffect(model.guideJump) {
        if (model.guideJump != 0 && channels.isNotEmpty()) {
            val index = if (model.guideJump < 0) 0 else channels.lastIndex
            state.scrollToItem(index); delay(100); requesters[channels[index].id]?.requestFocus()
        }
    }
}

@Composable private fun LibraryPage(model: AppModel) {
    Column(Modifier.fillMaxSize().background(ink).padding(36.dp), verticalArrangement = Arrangement.spacedBy(20.dp)) {
        Navigation(model)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(24.dp)) {
            items(model.home.shelves, key = { it.title }) { shelf ->
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(if (shelf.title == "Videos") "Video folders" else shelf.title, fontSize = 24.sp)
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(15.dp)) {
                        items(shelf.items, key = { "${it.kind}:${it.id}" }) { item -> ItemCard(item, model) }
                    }
                    if (shelf.items.isEmpty()) Text("Nothing here yet", color = muted)
                }
            }
        }
    }
}

@Composable private fun ItemCard(item: LibraryItem, model: AppModel, prefix: String = "") {
    Column(Modifier.width(160.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Artwork(item.imageURL, model.api, Modifier.width(160.dp).aspectRatio(item.artworkAspectRatio))
        Action("$prefix${item.title}", Modifier.fillMaxWidth()) { model.open(item) }
        Text(item.subtitle ?: if (item.played) "Watched" else if (item.positionTicks > 0) "Resume available" else "", color = muted, fontSize = 12.sp, maxLines = 1)
        if (item.positionTicks > 0 && !item.played && (item.runtimeTicks ?: 0) > 0) ProgressBar(item.positionTicks.toFloat() / item.runtimeTicks!!)
    }
}

@Composable private fun DetailPage(model: AppModel) {
    val detail = model.detail
    val seasons = detail?.children?.map { it.seasonNumber }?.distinct()?.sortedWith(nullsLast()) ?: emptyList()
    var selectedSeason by remember(detail?.item?.kind, detail?.item?.id) { mutableStateOf(seasons.firstOrNull()) }
    val children = if (detail?.item?.kind == "series") detail.children.filter { it.seasonNumber == selectedSeason } else detail?.children ?: emptyList()
    Column(Modifier.fillMaxSize().background(ink).padding(36.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
        Navigation(model)
        if (detail == null) Text("Choose an item in Library.") else LazyColumn(verticalArrangement = Arrangement.spacedBy(20.dp)) {
            item { Row(horizontalArrangement = Arrangement.spacedBy(28.dp)) {
                Artwork(detail.item.imageURL, model.api, Modifier.width(150.dp).aspectRatio(detail.item.artworkAspectRatio))
                Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    Text(detail.item.title, fontSize = 32.sp, fontWeight = FontWeight.Bold)
                    Text(detail.overview ?: detail.item.subtitle ?: "", color = muted, maxLines = 3)
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) { item { Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        if ((detail.streamURL != null && detail.item.playable) || detail.nextItemID != null) Action(if (detail.item.positionTicks > 0) "Resume" else "Play", autoFocus = true) { model.play(detail.item) }
                        if (detail.streamURL != null && detail.item.positionTicks > 0) Action("From beginning") { model.play(detail.item, true) }
                        if (detail.children.any { it.playable && it.kind in listOf("movie", "episode", "video") }) Action("Shuffle") { model.play(detail.item, shuffled = true) }
                        if (detail.item.kind != "jellyfinCollection") Action(if (detail.item.favorite) "★ Favorite" else "☆ Favorite") { model.favorite(detail.item) }
                        if (detail.item.kind == "videoGroup") Action(if (detail.numberedCourse) "Numbering on" else "Numbering off") { model.course() }
                    } } }
                }
            } }
            if (detail.channels.isNotEmpty()) item { Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                detail.channels.forEach { airing -> Action("${if (airing.current) "On now" else time(millis(airing.starts))} · Watch on ${airing.number}") { model.channels.channels.firstOrNull { it.number == airing.number }?.let(model::tune) } }
            } }
            if (detail.item.kind == "series" && seasons.isNotEmpty()) item {
                LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(seasons) { season -> Action((if (season == selectedSeason) "● " else "") + when (season) { null -> "Other episodes"; 0 -> "Specials"; else -> "Season $season" }) { selectedSeason = season } }
                }
            }
            detail.parent?.let { parent -> item { Action("‹ ${parent.title}") { model.open(parent) } } }
            if (!detail.folders.isNullOrEmpty()) item {
                Text("Folders", fontSize = 24.sp)
                LazyRow(horizontalArrangement = Arrangement.spacedBy(15.dp)) { items(detail.folders.orEmpty()) { folder -> ItemCard(folder, model) } }
            }
            itemsIndexed(children, key = { _, item -> "${item.kind}:${item.id}" }) { index, item ->
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Artwork(item.imageURL, model.api, Modifier.width(75.dp).aspectRatio(item.artworkAspectRatio))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Action("${if (detail.numberedCourse) "${index + 1}. " else if (item.episodeNumber != null) "E${item.episodeNumber} · " else ""}${item.title}", Modifier.fillMaxWidth()) { if (item.playable && item.kind in listOf("movie", "episode", "video")) model.play(item) else model.open(item) }
                        if (item.played) Text("✓ Watched", color = muted, fontSize = 12.sp)
                        else if (item.positionTicks > 0 && (item.runtimeTicks ?: 0) > 0) {
                            Text("In progress", color = muted, fontSize = 12.sp)
                            ProgressBar(item.positionTicks.toFloat() / item.runtimeTicks!!)
                        }
                    }
                    Action("Details") { model.open(item) }
                }
            }
            if (detail.similar.isNotEmpty()) item { Text("More Like This", fontSize = 24.sp); LazyRow(horizontalArrangement = Arrangement.spacedBy(15.dp)) { items(detail.similar) { ItemCard(it, model) } } }
        }
    }
}

@Composable private fun ProgressBar(value: Float) {
    Box(Modifier.fillMaxWidth().height(4.dp).background(Color(0xFF35465A))) {
        Box(Modifier.fillMaxWidth(value.coerceIn(0f, 1f)).fillMaxHeight().background(gold))
    }
}

@Composable private fun SettingsPage(model: AppModel) {
    val settings = model.settings
    Column(Modifier.fillMaxSize().background(ink).padding(36.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
        Navigation(model)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(14.dp)) {
            item { Text("Server-wide TV settings", color = gold, fontSize = 25.sp); Text("Changes apply to Apple TV, Android TV and Fire TV.", color = muted) }
            item { Action("Boot to last channel: ${if (settings.bootToLastChannel) "On" else "Off"}", autoFocus = true) { model.saveSettings(settings.copy(bootToLastChannel = !settings.bootToLastChannel)) } }
            item { Action("Info banner: ${settings.bannerSeconds} seconds") { model.saveSettings(settings.copy(bannerSeconds = cycle(settings.bannerSeconds, listOf(3, 5, 8)))) } }
            item { Action("Guide window: ${when (settings.guideWindowMinutes) { 120 -> "2 hours"; 150 -> "2½ hours"; else -> "3 hours" }}") { model.saveSettings(settings.copy(guideWindowMinutes = cycle(settings.guideWindowMinutes, listOf(120, 150, 180)))) } }
            item { Action("Hold to jump: ${if (settings.holdToJumpSeconds == 0) "Off" else "After ${settings.holdToJumpSeconds} seconds"}") { model.saveSettings(settings.copy(holdToJumpSeconds = cycle(settings.holdToJumpSeconds, listOf(2, 3, 0)))) } }
            item { Action("Auto Play: ${when (settings.autoPlay) { "next" -> "Play Next Item"; "prompt" -> "Prompt"; else -> "Off" }}") { model.saveSettings(settings.copy(autoPlay = cycle(settings.autoPlay, listOf("next", "prompt", "off")))) } }
            item { Action("Transition: ${when (settings.transition) { "clip" -> "Video clip"; "none" -> "None"; else -> "Static" }}") { model.saveSettings(settings.copy(transition = cycle(settings.transition, if (settings.transitionClipItemID != null) listOf("static", "clip", "none") else listOf("static", "none")))) } }
            item { Action("Wait for picture: ${if (settings.transitionWaitForReady) "On" else "Off"}") { model.saveSettings(settings.copy(transitionWaitForReady = !settings.transitionWaitForReady)) } }
            item { Action("Transition clip sound: ${if (settings.transitionSound) "On" else "Off"}") { model.saveSettings(settings.copy(transitionSound = !settings.transitionSound)) } }
            item { Text("This TV", color = gold, fontSize = 25.sp) }
            item { Action("Reduce Motion: ${if (model.reduceMotion) "On" else "Off"}") { model.setMotion(!model.reduceMotion) } }
            item { Text(model.address, color = muted); Action("Change server") { model.disconnect() } }
            item { Text("Credits", fontSize = 24.sp); Text("Jellyfin · TMDB · Jellyfin Auto Collections (KeksBombe) · ErsatzTV · Tunarr\nAndroidX Media3 · Jetpack Compose for TV\nPrimeTime plays media directly from Jellyfin.", color = muted) }
        }
    }
}
private fun <T> cycle(value: T, options: List<T>) = options[(options.indexOf(value) + 1) % options.size]

@Composable private fun Keypad(model: AppModel) {
    Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = .8f)), contentAlignment = Alignment.Center) {
        Column(Modifier.width(340.dp).background(panel, RoundedCornerShape(20.dp)).padding(28.dp), verticalArrangement = Arrangement.spacedBy(14.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(model.digits.ifEmpty { "Channel" }, color = gold, fontSize = 34.sp)
            val number = PlaybackRules.number(model.digits)
            Text(model.channels.channels.firstOrNull { it.number == number }?.name ?: "Enter up to three digits", color = muted)
            for (row in listOf(listOf(1, 2, 3), listOf(4, 5, 6), listOf(7, 8, 9))) Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                row.forEach { digit -> Action(digit.toString(), autoFocus = digit == 1) { model.typeDigit(digit) } }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Action("⌫") { model.digits = model.digits.dropLast(1) }; Action("0") { model.typeDigit(0) }; Action("Go") { model.commitDigits() }
            }
            Action("Cancel") { model.keypad = false; model.digits = "" }
        }
    }
    BackHandler { model.keypad = false; model.digits = "" }
}

private val images = android.util.LruCache<String, Bitmap>(32)
@Composable private fun Artwork(path: String?, api: APIClient?, modifier: Modifier) {
    val url = remember(path, api) { runCatching { path?.let { api?.url(it) } }.getOrNull() }
    var bitmap by remember(url) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(url) {
        bitmap = if (url != null && !url.endsWith(".svg")) images.get(url) ?: withContext(Dispatchers.IO) {
            runCatching {
                val connection = java.net.URL(url).openConnection() as HttpURLConnection
                try { connection.connectTimeout = 5000; connection.readTimeout = 5000; connection.instanceFollowRedirects = false
                    if (connection.responseCode == 200) connection.inputStream.use { BitmapFactory.decodeStream(it) } else null
                } finally { connection.disconnect() }
            }.getOrNull()?.also { images.put(url, it) }
        } else null
    }
    Box(modifier.clip(RoundedCornerShape(8.dp)).background(Color(0xFF243448)), contentAlignment = Alignment.Center) {
        if (bitmap != null) Image(bitmap!!.asImageBitmap(), contentDescription = null, modifier = Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else Text("PT", color = gold, fontSize = 22.sp)
    }
}
@Composable private fun ChannelLogo(channel: Channel, api: APIClient?, size: Dp) {
    if (channel.logoURL == "/api/channels/${channel.id}/logo") Box(Modifier.size(size).background(Color(0xFF293B50), RoundedCornerShape(6.dp)), contentAlignment = Alignment.Center) {
        Text(channel.name.split(' ').mapNotNull { it.firstOrNull()?.toString() }.take(2).joinToString(""), color = gold, fontSize = 16.sp)
    } else Artwork(channel.logoURL, api, Modifier.size(size))
}

@Composable private fun StaticTransition() {
    var frame by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) { while (isActive) { delay(65); frame++ } }
    Canvas(Modifier.fillMaxSize().background(Color.DarkGray)) {
        val random = kotlin.random.Random(frame)
        val cell = 8.dp.toPx()
        for (row in 0..(size.height / cell).toInt()) for (column in 0..(size.width / cell).toInt()) {
            val shade = random.nextFloat() * .45f
            drawRect(Color(shade, shade, shade), androidx.compose.ui.geometry.Offset(column * cell, row * cell), androidx.compose.ui.geometry.Size(cell, cell))
        }
    }
}
