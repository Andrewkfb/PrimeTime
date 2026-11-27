@file:androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
package com.andrewkfb.primetime

import android.app.Application
import android.view.KeyEvent
import android.content.Intent
import android.os.SystemClock
import androidx.media3.session.MediaSession
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.andrewkfb.primetime.core.*
import kotlinx.coroutines.*
import kotlin.time.Duration

enum class Screen { CONNECT, LIVE, GUIDE, LIBRARY, DETAIL, SETTINGS, DEMAND, SLEEPING }
class AppModel(application: Application) : AndroidViewModel(application) {
    private val preferences = application.getSharedPreferences("primetime", 0)
    val playback = PlaybackController(application, viewModelScope)
    val transition = ChannelTransition(application, viewModelScope)
    var screen by mutableStateOf(Screen.CONNECT)
    var address by mutableStateOf(preferences.getString("server", "") ?: "")
    var error by mutableStateOf<String?>(null)
    var connecting by mutableStateOf(false)
    var api: APIClient? = null; private set
    var channels by mutableStateOf(ChannelList(emptyList()))
    var settings by mutableStateOf(TVSettings())
    var reduceMotion by mutableStateOf(preferences.getBoolean("reduceMotion", false))
    var filter by mutableIntStateOf(-1)
    var guideFrom by mutableLongStateOf(halfHour())
    var guideRows by mutableStateOf<Map<Int, GuideChannel>>(emptyMap())
    var home by mutableStateOf(LibraryHome(emptyList()))
    var detail by mutableStateOf<Detail?>(null)
    var banner by mutableStateOf(false)
    var keypad by mutableStateOf(false)
    var tracksPicker by mutableStateOf(false)
    var sleepTimerPicker by mutableStateOf(false)
    private var sleepDeadline by mutableStateOf<Long?>(null)
    var sleepAtProgramEnd by mutableStateOf(false); private set
    val sleepTimerActive: Boolean get() = sleepDeadline != null || sleepAtProgramEnd
    val sleepTimerEndsAt: Long?
        get() = sleepDeadline?.let { System.currentTimeMillis() + it - SystemClock.elapsedRealtime() }
    val canSleepAtProgramEnd: Boolean get() = if (screen == Screen.DEMAND) playback.onDemand != null
        else playback.hasScheduledProgram && playback.ready
    var digits by mutableStateOf("")
    var guideJump by mutableIntStateOf(0)
    var holdHint by mutableStateOf(false)
    private var keyDownAt = 0L
    private var heldKey = 0
    private var jumped = false
    private var lastChannel: Channel? = null
    private var bannerTask: Job? = null
    private var sleepTimerTask: Job? = null
    private var digitsTask: Job? = null
    private var holdTask: Job? = null
    private var backgrounded = false
    private var connectionRun = 0
    private var guideRun = 0
    private var demandJob: Job? = null
    private var detailJob: Job? = null
    var guideSelection by mutableStateOf<Pair<Channel, Airing?>?>(null)
    private val guidePages = mutableSetOf<Int>()
    val filteredChannels: List<Channel> get() = channels.channels.filter {
        when (filter) { -2 -> it.favorite; -1 -> true; else -> filter in it.groupIDs }
    }
    private val mediaSession = MediaSession.Builder(application, playback.player)
        .setCallback(object : MediaSession.Callback {
            override fun onMediaButtonEvent(session: MediaSession, controllerInfo: MediaSession.ControllerInfo, intent: Intent): Boolean {
                @Suppress("DEPRECATION") val event = intent.getParcelableExtra<KeyEvent>(Intent.EXTRA_KEY_EVENT)
                return if (event != null && key(event)) true else super.onMediaButtonEvent(session, controllerInfo, intent)
            }
        }).build()
    init {
        playback.onChanged = { showBanner() }
        playback.onFinished = { navigate(Screen.DETAIL) }
        playback.onProgramEnded = {
            if (sleepAtProgramEnd) { stopForSleepTimer(); true } else false
        }
        if (address.isNotEmpty()) connect()
        viewModelScope.launch {
            while (isActive) { delay(60_000); if (api != null && !backgrounded) refresh() }
        }
    }
    private fun launch(block: suspend () -> Unit) = viewModelScope.launch {
        try { block() } catch (cancel: CancellationException) { throw cancel }
        catch (failure: Exception) { error = failure.message?.takeUnless { "://" in it } ?: "The request failed. Try again." }
    }
    fun connect() {
        setSleepTimer(null)
        cancelLibraryRequests(); playback.stop()
        val token = ++connectionRun
        connecting = true; error = null
        launch {
            try {
                val client = APIClient(APIClient.serverAddress(address))
                check(client.health().status == "ok") { "The server is not ready." }
                val list = client.channels(); val shared = client.settings()
                viewModelScope.launch { client.recordConnection() }
                if (token != connectionRun) return@launch
                api = client; address = client.base.toString().trimEnd('/')
                preferences.edit().putString("server", address).apply()
                channels = list; settings = shared; transition.configure(client, shared); guideRows = emptyMap(); guidePages.clear()
                detail = null; home = LibraryHome(emptyList()); guideSelection = null
                screen = Screen.GUIDE
                if (shared.bootToLastChannel) list.channels.firstOrNull { it.number == preferences.getInt("lastChannel", -1) }?.let { tune(it) }
                refreshGuide()
            } finally { if (token == connectionRun) connecting = false }
        }
    }
    fun tune(channel: Channel) {
        val client = api ?: return
        cancelLibraryRequests()
        if (playback.channel?.id != channel.id) lastChannel = playback.channel
        preferences.edit().putInt("lastChannel", channel.number).apply()
        playback.tune(channel, client); transition.show(settings, reduceMotion) { playback.ready }; screen = Screen.LIVE; keypad = false; digits = ""; showBanner()
    }
    fun step(direction: Int) {
        val number = PlaybackRules.step(playback.channel?.number ?: 0, direction, filteredChannels.map { it.number })
        channels.channels.firstOrNull { it.number == number }?.let(::tune)
    }
    fun previousChannel() { lastChannel?.let(::tune) }
    fun showBanner() {
        banner = true; bannerTask?.cancel()
        bannerTask = viewModelScope.launch { delay(settings.bannerSeconds * 1000L); banner = false }
    }
    fun pinBanner() { bannerTask?.cancel(); banner = true }

    fun setSleepTimer(duration: Duration?) {
        sleepTimerPicker = false
        sleepTimerTask?.cancel()
        sleepTimerTask = null
        sleepAtProgramEnd = false
        playback.stopsAfterProgram = false
        sleepDeadline = duration?.let { SystemClock.elapsedRealtime() + it.inWholeMilliseconds }
        if (duration != null) {
            sleepTimerTask = viewModelScope.launch {
                delay(duration.inWholeMilliseconds)
                expireSleepTimerIfDue()
            }
        }
    }

    fun setSleepTimerAtProgramEnd() {
        if (!canSleepAtProgramEnd) return
        setSleepTimer(null)
        sleepAtProgramEnd = true
        playback.stopsAfterProgram = true
    }

    private fun expireSleepTimerIfDue() {
        val deadline = sleepDeadline ?: return
        if (SystemClock.elapsedRealtime() < deadline) return
        stopForSleepTimer()
    }

    private fun stopForSleepTimer() {
        screen = Screen.SLEEPING
        cancelLibraryRequests()
        bannerTask?.cancel()
        digitsTask?.cancel()
        holdTask?.cancel()
        holdHint = false
        banner = false
        tracksPicker = false
        keypad = false
        digits = ""
        error = null
        transition.hide()
        playback.stop()
        setSleepTimer(null)
    }

    fun navigate(destination: Screen) {
        cancelLibraryRequests()
        if (screen == Screen.DEMAND && destination != Screen.DEMAND) {
            playback.stop(); channels.channels.firstOrNull { it.number == preferences.getInt("lastChannel", -1) }?.let { playback.tune(it, api!!) }
        }
        screen = destination; banner = false
        if (destination == Screen.GUIDE) refreshGuide()
        if (destination == Screen.LIBRARY) launch { home = api!!.home() }
    }
    fun back(): Boolean {
        if (sleepTimerPicker) { sleepTimerPicker = false; return true }
        if (tracksPicker) { tracksPicker = false; return true }
        if (keypad) { keypad = false; digits = ""; return true }
        cancelLibraryRequests()
        when (screen) {
            Screen.CONNECT -> return false
            Screen.LIVE -> { screen = Screen.GUIDE; banner = false; refreshGuide() }
            Screen.DEMAND -> navigate(Screen.DETAIL)
            Screen.DETAIL -> navigate(Screen.LIBRARY)
            Screen.SLEEPING -> navigate(Screen.GUIDE)
            else -> if (playback.channel != null) screen = Screen.LIVE else if (screen != Screen.GUIDE) navigate(Screen.GUIDE) else return false
        }
        return true
    }
    fun refreshGuide() {
        guideRun++; guideRows = emptyMap(); guidePages.clear()
        if (guideFrom < halfHour()) guideFrom = halfHour()
        loadGuidePage(0)
    }
    fun pageGuide(direction: Int) {
        guideFrom = (guideFrom + direction * 30 * 60_000L).coerceIn(halfHour(), halfHour() + 7 * 24 * 3600_000L - settings.guideWindowMinutes * 60_000L)
        refreshGuide()
    }
    fun loadGuidePage(page: Int) {
        val client = api ?: return
        if (!guidePages.add(page)) return
        val token = guideRun
        launch {
            try {
                val result = client.guide(guideFrom, guideFrom + settings.guideWindowMinutes * 60_000L, offset = page * 20)
                if (token == guideRun) guideRows = guideRows + result.channels.associateBy { it.channel.id }
            } catch (error: Exception) { guidePages.remove(page); throw error }
        }
    }
    fun filter(value: Int) { filter = value }
    fun favorite(channel: Channel) = launch {
        val updated = api!!.favorite(channel)
        channels = channels.copy(channels = channels.channels.map { if (it.id == updated.id) updated else it })
    }
    private fun cancelLibraryRequests() {
        demandJob?.cancel(); demandJob = null
        detailJob?.cancel(); detailJob = null
        playback.cancelPendingDemand()
    }
    fun open(item: LibraryItem) {
        cancelLibraryRequests()
        val client = api ?: return
        detailJob = launch {
            val loaded = client.detail(item)
            currentCoroutineContext().ensureActive()
            if (api === client) { detail = loaded; screen = Screen.DETAIL }
        }
    }
    fun favorite(item: LibraryItem) = launch {
        val updated = api!!.favorite(item)
        if (detail?.item?.id == updated.id && detail?.item?.kind == updated.kind) detail = detail?.copy(item = updated)
        home = api!!.home()
    }
    fun course() = launch {
        val current = detail ?: return@launch
        api!!.course(current.item.id, !current.numberedCourse)
        detail = current.copy(numberedCourse = !current.numberedCourse)
    }
    fun play(item: LibraryItem, beginning: Boolean = false, shuffled: Boolean = false) {
        cancelLibraryRequests()
        val client = api ?: return
        val parent = detail
        demandJob = launch {
            if (playback.startDemand(item, client, settings, parent, beginning, shuffled)) {
                transition.show(settings, reduceMotion) { playback.ready }
                screen = Screen.DEMAND
            }
        }
    }
    fun playNext() {
        cancelLibraryRequests()
        demandJob = launch { playback.playNext(); currentCoroutineContext().ensureActive(); if (playback.onDemand != null) screen = Screen.DEMAND }
    }
    fun saveSettings(updated: TVSettings) = launch { settings = api!!.saveSettings(updated); transition.configure(api!!, settings) }
    fun setMotion(value: Boolean) { reduceMotion = value; preferences.edit().putBoolean("reduceMotion", value).apply() }
    fun disconnect() {
        setSleepTimer(null)
        cancelLibraryRequests(); connectionRun++; guideRun++; playback.stop(); transition.hide()
        api = null; connecting = false; detail = null; home = LibraryHome(emptyList()); guideSelection = null; screen = Screen.CONNECT
    }
    fun foreground() {
        backgrounded = false
        expireSleepTimerIfDue()
        playback.foreground()
        if (api != null) refresh()
    }
    fun background() { cancelLibraryRequests(); backgrounded = true; playback.background(); transition.hide() }
    fun refresh() = launch {
        channels = api!!.channels(); settings = api!!.settings(); transition.configure(api!!, settings)
        if (screen == Screen.GUIDE) refreshGuide()
        if (screen == Screen.LIBRARY) home = api!!.home()
    }
    fun typeDigit(digit: Int) {
        if (digits.length >= 3) digits = ""
        digits += digit; keypad = true
        digitsTask?.cancel()
        digitsTask = viewModelScope.launch { delay(if (digits.length == 3) 350 else 1500); commitDigits() }
    }
    fun commitDigits() {
        if (digits.isEmpty()) return
        val selected = channels.channels.firstOrNull { it.number == PlaybackRules.number(digits) }
        if (selected == null) error = "No channel $digits" else tune(selected)
        digits = ""; keypad = false
    }
    fun key(event: KeyEvent): Boolean {
        val code = event.keyCode
        if (error != null) return false
        if (tracksPicker || sleepTimerPicker || screen == Screen.SLEEPING) return false
        if (code == KeyEvent.KEYCODE_BACK) return false // Activity's Back dispatcher owns Back.
        if (code in KeyEvent.KEYCODE_0..KeyEvent.KEYCODE_9 && screen != Screen.CONNECT) {
            if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) typeDigit(code - KeyEvent.KEYCODE_0)
            return true
        }
        if (keypad) return code in listOf(KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_MEDIA_PLAY, KeyEvent.KEYCODE_MEDIA_PAUSE, KeyEvent.KEYCODE_MEDIA_REWIND, KeyEvent.KEYCODE_MEDIA_FAST_FORWARD)
        if (screen == Screen.GUIDE && code in listOf(KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN) && settings.holdToJumpSeconds > 0) {
            if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) {
                keyDownAt = event.eventTime; heldKey = code; jumped = false
                holdTask?.cancel(); holdTask = viewModelScope.launch {
                    delay(1000); holdHint = true
                    delay((settings.holdToJumpSeconds * 1000L - 1000).coerceAtLeast(0))
                    if (heldKey == code) { guideJump = if (code == KeyEvent.KEYCODE_DPAD_UP) -(kotlin.math.abs(guideJump) + 1) else kotlin.math.abs(guideJump) + 1; jumped = true; holdHint = false }
                }
            }
            if (event.action == KeyEvent.ACTION_UP) { heldKey = 0; holdTask?.cancel(); holdHint = false; return jumped }
            if (event.repeatCount > 0) return true
        }
        if (event.action != KeyEvent.ACTION_DOWN || event.repeatCount > 0) return false
        if (screen == Screen.GUIDE && code == KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE) { keypad = true; return true }
        if (playback.channel != null || playback.onDemand != null) when (code) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE -> { playback.togglePause(); if (screen in listOf(Screen.LIVE, Screen.DEMAND)) showBanner(); return true }
            KeyEvent.KEYCODE_MEDIA_PLAY -> { if (playback.paused) playback.togglePause(); return true }
            KeyEvent.KEYCODE_MEDIA_PAUSE -> { if (!playback.paused) playback.togglePause(); return true }
            KeyEvent.KEYCODE_MEDIA_REWIND -> { playback.skip(-10); return true }
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> { playback.skip(30); return true }
        }
        if (screen in listOf(Screen.LIVE, Screen.DEMAND)) when (code) {
            KeyEvent.KEYCODE_CHANNEL_UP -> { if (screen == Screen.LIVE) step(1); return true }
            KeyEvent.KEYCODE_CHANNEL_DOWN -> { if (screen == Screen.LIVE) step(-1); return true }
            KeyEvent.KEYCODE_DPAD_UP -> if (screen == Screen.LIVE && !banner) { step(1); return true }
            KeyEvent.KEYCODE_DPAD_DOWN -> if (screen == Screen.LIVE && !banner) { step(-1); return true }
            KeyEvent.KEYCODE_DPAD_LEFT -> if (!banner) { playback.skip(-10); showBanner(); return true }
            KeyEvent.KEYCODE_DPAD_RIGHT -> if (!banner) { playback.skip(30); showBanner(); return true }
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER -> if (!banner) { pinBanner(); return true }
        }
        return false
    }
    override fun onCleared() { mediaSession.release(); playback.release(); transition.release() }
    companion object { fun halfHour(): Long = System.currentTimeMillis() / 1_800_000 * 1_800_000 }
}
