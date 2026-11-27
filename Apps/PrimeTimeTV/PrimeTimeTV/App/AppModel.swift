import AVFoundation
import Observation
import PrimeTimeCore
import SwiftUI

/// Which channels the guide shows, and which channel up and down step through.
enum ChannelFilter: Hashable {
    case all
    case favorites
    case group(Int)
}

struct Toast: Equatable {
    enum Icon { case check, star, starOutline, live, restart, guide, warning }
    var id = UUID()
    var text: String
    var icon: Icon
}

enum BannerAction: Equatable {
    case startOver, returnToLive, favorite, guide, keypad, lastChannel, tracks, library, settings, sleepTimer
}

/// The on-screen keypad (the Siri Remote has no number keys).
struct KeypadState: Equatable {
    static let keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "del", "0", "ok"]
    var entry = ChannelNumberEntry()
    var focus = 0
    var error: String?
}

/// App state shared by every screen. The player and guide take remote input through `handle(_:)`;
/// the settings and server screens use native focus.
@MainActor @Observable
final class AppModel {
    enum Screen: Equatable { case connecting, setup, player, guide, library, onDemand, settings, sleeping }

    private static let serverKey = "server"
    private static let lastChannelKey = "lastChannel"
    private static let previousChannelKey = "previousChannel"
    private static let reduceMotionKey = "reduceMotion"

    var screen = Screen.connecting
    private(set) var api: APIClient?
    private(set) var connectionError: String?
    private(set) var settings = AppleTVSettings()
    private(set) var channels: [ChannelSummary] = []
    private(set) var groups: [ChannelGroupInfo] = []
    private(set) var filter = ChannelFilter.all
    private(set) var previousChannelNumber: Int?

    let live = LivePlayer()
    let guide = GuideModel()
    let onDemand = OnDemandModel()
    let transitionPlayer = AVPlayer()
    @ObservationIgnored private(set) lazy var input = InputRouter(model: self)

    // Overlays
    private(set) var bannerVisible = false
    var tracksPickerVisible = false
    var sleepTimerPickerVisible = false
    private(set) var sleepAtProgramEnd = false
    private var sleepDeadline: ContinuousClock.Instant?
    var sleepTimerActive: Bool { sleepDeadline != nil || sleepAtProgramEnd }
    var sleepTimerEndsAt: Date? {
        guard let sleepDeadline else { return nil }
        let remaining = sleepClock.now.duration(to: sleepDeadline).components
        return Date().addingTimeInterval(Double(remaining.seconds) + Double(remaining.attoseconds) / 1e18)
    }
    var canSleepAtProgramEnd: Bool {
        screen == .onDemand ? onDemand.playing != nil : live.status == .playing && live.hasScheduledProgram
    }
    /// Select on the banner moves focus onto its buttons.
    private(set) var bannerFocus: Int?
    private(set) var keypad: KeypadState?
    /// Digits typed on a keyboard or IR remote.
    private(set) var numberEntry: ChannelNumberEntry?
    private(set) var numberError: String?
    private(set) var toast: Toast?
    private(set) var transitionVisible = false
    private(set) var transitionClipReady = false
    /// Per device: on, or follow the system setting.
    var reduceMotionAlways: Bool {
        didSet { UserDefaults.standard.set(reduceMotionAlways, forKey: Self.reduceMotionKey) }
    }

    var reduceMotion: Bool { reduceMotionAlways || UIAccessibility.isReduceMotionEnabled }

    /// While true, the root controller sends every press here instead of the focus engine.
    var capturesRemote: Bool {
        !tracksPickerVisible && !sleepTimerPickerVisible && (keypad != nil || screen == .player || screen == .guide)
    }

    var serverAddress: String { UserDefaults.standard.string(forKey: Self.serverKey) ?? "" }

    @ObservationIgnored private var bannerTask: Task<Void, Never>?
    @ObservationIgnored private var toastTask: Task<Void, Never>?
    @ObservationIgnored private var numberTask: Task<Void, Never>?
    @ObservationIgnored private var keypadTask: Task<Void, Never>?
    @ObservationIgnored private var transitionTask: Task<Void, Never>?
    @ObservationIgnored private var sleepTimerTask: Task<Void, Never>?
    private let sleepClock = ContinuousClock()
    @ObservationIgnored private var cachedTransitionURL: URL?
    @ObservationIgnored private var refreshTask: Task<Void, Never>?
    @ObservationIgnored private var lineupLoaded = Date.distantPast

    init() {
        reduceMotionAlways = UserDefaults.standard.bool(forKey: Self.reduceMotionKey)
        previousChannelNumber = UserDefaults.standard.object(forKey: Self.previousChannelKey) as? Int
        live.onAiringChanged = { [weak self] _ in self?.airingChanged() }
        live.onWatched = { [weak self] airing in self?.reportWatched(airing) }
        live.onProblem = { [weak self] airing, message in self?.reportProblem(airing, message: message) }
        live.onProgramEnded = { [weak self] in
            guard let self, [.player, .guide, .settings].contains(self.screen) else { return }
            _ = self.sleepAfterProgramIfArmed()
        }
        onDemand.onFinished = { [weak self] in self?.backToLibrary() }
        onDemand.onProgramEnded = { [weak self] in self?.sleepAfterProgramIfArmed() ?? false }
    }

    // MARK: Connecting

    func start() {
        if let override = ProcessInfo.processInfo.environment["PRIMETIME_SERVER"], !override.isEmpty {
            UserDefaults.standard.set(override, forKey: Self.serverKey)
        }
        guard let url = APIClient.serverURL(from: serverAddress) else {
            screen = .setup
            return
        }
        connect(to: url, boot: true)
        refreshTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(300))
                self?.refresh()
            }
        }
    }

    /// Connects, loads the lineup and settings, then boots into the last channel (a server setting).
    func connect(to url: URL, boot: Bool) {
        let api = APIClient(base: url)
        screen = .connecting
        connectionError = nil
        Task {
            do {
                _ = try await api.health()
                async let lineup = api.channels()
                async let settings = api.settings()
                let (list, loaded) = try await (lineup, settings)
                self.api = api
                UserDefaults.standard.set(url.absoluteString, forKey: Self.serverKey)
                apply(list)
                self.settings = loaded
                Task { await api.recordConnection() }
                prepareTransitionClip()
                if boot { bootChannel() } else { screen = live.channel == nil ? .guide : .player }
            } catch {
                let address = [url.host(), url.port.map(String.init)].compactMap { $0 }.joined(separator: ":")
                connectionError = "Can't reach PrimeTime at \(address.isEmpty ? url.absoluteString : address). \(error.localizedDescription)"
            }
        }
    }

    func connect(address: String) -> String? {
        guard let url = APIClient.serverURL(from: address) else { return APIError.invalidAddress.errorDescription }
        setSleepTimer(nil)
        live.stop()
        connect(to: url, boot: true)
        return nil
    }

    func retry() {
        if let url = APIClient.serverURL(from: serverAddress) { connect(to: url, boot: live.channel == nil) } else { screen = .setup }
    }

    private func bootChannel() {
        let last = UserDefaults.standard.object(forKey: Self.lastChannelKey) as? Int
        if settings.bootToLastChannel, let channel = channels.first(where: { $0.number == last }) ?? channels.first {
            tune(channel, transition: false)
        } else {
            openGuide()
        }
    }

    /// Every five minutes and when the app comes back: the lineup, settings and guide.
    func refresh() {
        guard let api else { return }
        Task {
            guard let list = try? await api.channels() else { return }
            apply(list)
            if let loaded = try? await api.settings() { settings = loaded; prepareTransitionClip() }
            guide.invalidate()
            if screen == .guide { reloadGuideRows() }
        }
    }

    private func apply(_ list: ChannelList) {
        lineupLoaded = Date()
        channels = list.channels.sorted { $0.number < $1.number }
        groups = list.groups
        if case .group(let id) = filter, !groups.contains(where: { $0.id == id }) { filter = .all }
        if let current = live.channel, let updated = channels.first(where: { $0.id == current.id }) { live.update(updated) }
    }

    // MARK: Channels

    var currentChannel: ChannelSummary? { live.channel }

    func channels(in filter: ChannelFilter) -> [ChannelSummary] {
        switch filter {
        case .all: channels
        case .favorites: channels.filter(\.favorite)
        case .group(let id): channels.filter { $0.groupIDs.contains(id) }
        }
    }

    var filters: [(filter: ChannelFilter, name: String, count: Int)] {
        [(.all, "All", channels.count), (.favorites, "Favorites", channels(in: .favorites).count)]
            + groups.map { (.group($0.id), $0.name, channels(in: .group($0.id)).count) }
    }

    func tune(_ channel: ChannelSummary, transition: Bool = true) {
        guard let api else { return }
        onDemand.stop()
        if let current = live.channel, current.id != channel.id {
            previousChannelNumber = current.number
            UserDefaults.standard.set(current.number, forKey: Self.previousChannelKey)
        }
        UserDefaults.standard.set(channel.number, forKey: Self.lastChannelKey)
        closeOverlays()
        if transition, settings.transition != .none, !reduceMotion { showTransition() }
        live.tune(channel, api: api)
        screen = .player
        showBanner()
    }

    func channelStep(_ direction: Int) {
        let numbers = channels(in: filter).map(\.number)
        let list = numbers.isEmpty ? channels.map(\.number) : numbers
        guard let current = live.channel?.number ?? list.first,
              let number = ChannelNavigation.step(from: current, direction: direction, in: list),
              let channel = channels.first(where: { $0.number == number }) else { return }
        tune(channel)
    }

    func tuneLastChannel() {
        guard let number = previousChannelNumber, let channel = channels.first(where: { $0.number == number }) else {
            show(Toast(text: "No last channel yet", icon: .guide))
            return
        }
        tune(channel)
    }

    func toggleFavorite(_ channel: ChannelSummary) {
        guard let api else { return }
        Task {
            do {
                let updated = try await api.setFavorite(channelID: channel.id, !channel.favorite)
                if let index = channels.firstIndex(where: { $0.id == updated.id }) { channels[index] = updated }
                live.update(updated)
                show(Toast(text: updated.favorite ? "Added \(updated.name) to Favorites" : "Removed \(updated.name) from Favorites",
                           icon: updated.favorite ? .star : .starOutline))
                if screen == .guide { reloadGuideRows() }
            } catch {
                show(Toast(text: "Couldn't change the favorite: \(error.localizedDescription)", icon: .warning))
            }
        }
    }

    // MARK: Reports

    private func airingChanged() {
        if screen == .player { showBanner() }
    }

    private func reportWatched(_ airing: Airing) {
        guard let api else { return }
        Task {
            do {
                try await api.markPlayed(itemID: airing.itemID)
                let name = airing.kind == "episode" ? "\(airing.title) · \(airing.shortName)" : airing.title
                show(Toast(text: "Marked “\(name)” watched in Jellyfin", icon: .check))
            } catch {
                show(Toast(text: "Couldn't mark “\(airing.title)” watched", icon: .warning))
            }
        }
    }

    private func reportProblem(_ airing: Airing, message: String) {
        guard airing.itemID > 0 else { return }
        guard let api else { return }
        let report = PlaybackProblemReport(itemID: airing.itemID, channelID: airing.channelID, airingID: airing.id, message: message)
        Task { _ = try? await api.report(report) }
        if screen == .player { showBanner() }
    }

    // MARK: Banner

    static let bannerColumns = 5

    var bannerActions: [BannerAction] {
        var actions: [BannerAction] = []
        if live.status == .playing, live.current?.airingKind == "live" {
            if live.isBehindLive { actions.append(.returnToLive) }
        } else if live.status == .playing { actions.append(live.isBehindLive ? .returnToLive : .startOver) }
        actions += [.favorite, .guide, .keypad]
        if live.status == .playing { actions.append(.tracks) }
        actions += [.library, .settings, .sleepTimer]
        if previousChannelNumber != nil { actions.append(.lastChannel) }
        return actions
    }

    func showBanner() {
        guard screen == .player else { return }
        bannerVisible = true
        bannerTask?.cancel()
        bannerTask = Task { [weak self] in
            guard let seconds = self?.settings.bannerSeconds else { return }
            try? await Task.sleep(for: .seconds(seconds))
            // It stays up while paused (and while its buttons have focus).
            while let self, !Task.isCancelled, self.live.isPaused || self.bannerFocus != nil {
                try? await Task.sleep(for: .seconds(2))
            }
            guard !Task.isCancelled else { return }
            self?.hideBanner()
        }
    }

    func hideBanner() {
        bannerTask?.cancel()
        bannerVisible = false
        bannerFocus = nil
    }

    private func run(_ action: BannerAction) {
        switch action {
        case .startOver:
            guard let current = live.current else { return }
            live.startOver()
            show(Toast(text: "Start Over: “\(current.shortName)” from the beginning", icon: .restart))
            bannerFocus = 0
            showBanner()
        case .returnToLive:
            live.returnToLive()
            show(Toast(text: "Back to live", icon: .live))
            bannerFocus = 0
            showBanner()
        case .favorite:
            if let channel = live.channel { toggleFavorite(channel) }
            showBanner()
        case .guide:
            openGuide()
        case .library:
            openLibrary()
        case .settings:
            openSettings()
        case .keypad:
            openKeypad()
        case .lastChannel:
            tuneLastChannel()
        case .tracks:
            tracksPickerVisible = true
        case .sleepTimer:
            sleepTimerPickerVisible = true
        }
    }

    // MARK: Sleep Timer

    func setSleepTimer(_ duration: Duration?) {
        sleepTimerPickerVisible = false
        sleepTimerTask?.cancel()
        sleepTimerTask = nil
        sleepDeadline = nil
        sleepAtProgramEnd = false
        live.stopsAfterProgram = false
        guard let duration else { return }
        let deadline = sleepClock.now.advanced(by: duration)
        sleepDeadline = deadline
        sleepTimerTask = Task { [weak self, sleepClock] in
            try? await sleepClock.sleep(until: deadline)
            guard !Task.isCancelled else { return }
            self?.expireSleepTimerIfDue()
        }
    }

    func setSleepTimerAtProgramEnd() {
        guard canSleepAtProgramEnd else { return }
        setSleepTimer(nil)
        sleepAtProgramEnd = true
        live.stopsAfterProgram = true
    }

    private func expireSleepTimerIfDue() {
        guard let sleepDeadline, sleepClock.now >= sleepDeadline else { return }
        stopForSleepTimer()
    }

    private func sleepAfterProgramIfArmed() -> Bool {
        guard sleepAtProgramEnd else { return false }
        stopForSleepTimer()
        return true
    }

    private func stopForSleepTimer() {
        screen = .sleeping
        tracksPickerVisible = false
        hideBanner()
        closeOverlays()
        toast = nil
        stopTransition()
        live.stop()
        onDemand.stop()
        setSleepTimer(nil)
    }

    func foreground() {
        expireSleepTimerIfDue()
        refresh()
        if screen != .sleeping { live.resumeAfterBackground() }
    }

    // MARK: Transitions and toasts

    private func showTransition() {
        transitionVisible = true
        transitionClipReady = settings.transition == .clip && cachedTransitionURL != nil
        if transitionClipReady, let cachedTransitionURL {
            transitionPlayer.isMuted = !settings.transitionSound
            transitionPlayer.replaceCurrentItem(with: AVPlayerItem(url: cachedTransitionURL))
            transitionPlayer.play()
        }
        transitionTask?.cancel()
        transitionTask = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(350))
            // A clip can cover at most three seconds of buffering; static keeps its four-second cap.
            var waited = 0
            while let self, !Task.isCancelled, self.settings.transitionWaitForReady,
                  waited < (self.settings.transition == .clip ? 26 : 36) {
                let ready = self.screen == .onDemand
                    ? self.onDemand.player.currentItem?.status == .readyToPlay : self.live.hasPicture
                if ready { break }
                try? await Task.sleep(for: .milliseconds(100))
                waited += 1
            }
            guard !Task.isCancelled else { return }
            self?.stopTransition()
        }
    }

    private func stopTransition() {
        transitionTask?.cancel()
        transitionVisible = false
        transitionPlayer.pause()
        transitionPlayer.replaceCurrentItem(with: nil)
    }

    private func prepareTransitionClip() {
        cachedTransitionURL = nil
        guard settings.transition == .clip, let id = settings.transitionClipItemID, let api else { return }
        Task {
            do {
                let folder = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
                    .appendingPathComponent("PrimeTimeTransitions", isDirectory: true)
                try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
                let local = folder.appendingPathComponent("\(id).mp4")
                if !FileManager.default.fileExists(atPath: local.path) {
                    let item = OnDemandItem(id: id, kind: "video", title: "Transition")
                    guard let address = try await api.onDemandDetail(item).streamURL,
                          let remote = URL(string: address) else { return }
                    let (downloaded, response) = try await URLSession.shared.download(from: remote)
                    guard (response as? HTTPURLResponse)?.statusCode == 200 else { return }
                    try FileManager.default.moveItem(at: downloaded, to: local)
                }
                guard settings.transitionClipItemID == id else { return }
                cachedTransitionURL = local
            } catch {
                show(Toast(text: "Couldn't cache the transition clip", icon: .warning))
            }
        }
    }

    func show(_ toast: Toast) {
        self.toast = toast
        toastTask?.cancel()
        toastTask = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(2600))
            guard !Task.isCancelled else { return }
            self?.toast = nil
        }
    }

    // MARK: Number entry

    private func typeDigit(_ digit: Int) {
        var entry = numberEntry ?? ChannelNumberEntry()
        if entry.isComplete { entry.clear() }
        entry.type(digit)
        numberEntry = entry
        numberError = nil
        armNumberCommit(after: entry.isComplete ? 0.5 : 1.7)
    }

    private func armNumberCommit(after seconds: Double) {
        numberTask?.cancel()
        numberTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled else { return }
            self?.commitNumber()
        }
    }

    private func commitNumber() {
        numberTask?.cancel()
        guard let entry = numberEntry else { return }
        guard case .channel(let channel) = entry.match(in: channels) else {
            numberError = "No channel \(entry.digits)"
            numberTask = Task { [weak self] in
                try? await Task.sleep(for: .milliseconds(1300))
                guard !Task.isCancelled else { return }
                self?.numberEntry = nil
                self?.numberError = nil
            }
            return
        }
        numberEntry = nil
        go(to: channel)
    }

    /// In the guide a number jumps to that row; elsewhere it tunes.
    private func go(to channel: ChannelSummary) {
        if screen == .guide { guideJump(to: channel) } else { tune(channel) }
    }

    func openKeypad() {
        numberEntry = nil
        if screen == .player { hideBanner() }
        keypad = KeypadState()
    }

    func closeKeypad() {
        keypadTask?.cancel()
        keypad = nil
    }

    private func keypadPress(_ key: String) {
        guard var state = keypad else { return }
        keypadTask?.cancel()
        state.error = nil
        switch key {
        case "del": state.entry.deleteLast()
        case "ok":
            keypad = state
            commitKeypad()
            return
        default:
            if let digit = Int(key), state.entry.type(digit) {
                keypadTask = Task { [weak self] in
                    try? await Task.sleep(for: .milliseconds(600))
                    guard !Task.isCancelled else { return }
                    self?.commitKeypad()
                }
            }
        }
        keypad = state
    }

    private func commitKeypad() {
        guard var state = keypad else { return }
        keypadTask?.cancel()
        guard case .channel(let channel) = state.entry.match(in: channels) else {
            state.error = state.entry.digits.isEmpty ? "Type a channel number" : "No channel \(state.entry.digits)"
            state.entry.clear()
            keypad = state
            return
        }
        closeKeypad()
        go(to: channel)
    }

    private func closeOverlays() {
        closeKeypad()
        numberTask?.cancel()
        numberEntry = nil
        numberError = nil
        bannerFocus = nil
    }

    // MARK: Guide

    func openGuide() {
        guard let api else { return }
        if screen == .library || screen == .settings { live.player.play() }
        hideBanner()
        closeOverlays()
        screen = .guide
        guide.open(api: api, rows: channels(in: filter), focusChannelID: live.channel?.id, windowMinutes: settings.guideWindowMinutes)
        // Channels added in the admin show up the next time the guide opens.
        if Date().timeIntervalSince(lineupLoaded) > 60 { refresh() }
    }

    func backToLive() {
        closeOverlays()
        guard live.channel != nil else {
            show(Toast(text: "Pick a channel to start watching", icon: .guide))
            return
        }
        screen = .player
        showBanner()
    }

    func openSettings() {
        closeOverlays()
        hideBanner()
        screen = .settings
    }

    func openLibrary() {
        guard let api else { return }
        onDemand.clearDetail()
        closeOverlays()
        hideBanner()
        live.player.pause()
        screen = .library
        Task { await onDemand.load(api: api) }
    }

    func openOnDemand(_ item: OnDemandItem, fromBeginning: Bool = false, shuffled: Bool = false) {
        Task {
            guard screen == .library else { return }
            let started = await onDemand.start(item, fromBeginning: fromBeginning, shuffled: shuffled, settings: settings)
            guard screen == .library else { return }
            if started {
                if !reduceMotion, settings.transition != .none { showTransition() }
                screen = .onDemand
            } else {
                show(Toast(text: onDemand.error ?? "Nothing playable in this item", icon: .warning))
            }
        }
    }

    func backToLibrary() {
        onDemand.stop()
        screen = .library
        if let api { Task { await onDemand.load(api: api) } }
    }

    func leaveLibrary() {
        if let channel = live.channel { tune(channel, transition: false) }
        else { openGuide() }
    }

    func setFilter(_ newFilter: ChannelFilter) {
        filter = newFilter
        reloadGuideRows()
    }

    private func reloadGuideRows() {
        guide.setRows(channels(in: filter))
    }

    private func guideJump(to channel: ChannelSummary) {
        if !channels(in: filter).contains(where: { $0.id == channel.id }) { setFilter(.all) }
        guide.focus(channelID: channel.id)
        show(Toast(text: "Jumped to \(channel.number) \(channel.name)", icon: .guide))
    }

    func guideJumpToEdge(top: Bool) {
        guide.jump(toTop: top)
        show(Toast(text: top ? "Top of the guide" : "Bottom of the guide", icon: .guide))
    }

    // MARK: Settings

    func save(_ changed: AppleTVSettings, describing change: String) {
        guard let api else { return }
        let previous = settings
        settings = changed
        Task {
            do {
                settings = try await api.save(changed)
                prepareTransitionClip()
                show(Toast(text: "\(change) · saved for all TV apps", icon: .check))
            } catch {
                settings = previous
                show(Toast(text: "Couldn't save: \(error.localizedDescription)", icon: .warning))
            }
        }
    }

    // MARK: Remote

    func handle(_ key: RemoteKey) {
        if tracksPickerVisible {
            if key == .menu { tracksPickerVisible = false }
            return
        }
        if keypad != nil {
            keypadKey(key)
            return
        }
        if case .digit(let digit) = key {
            if screen == .player || screen == .guide { typeDigit(digit) }
            return
        }
        if numberEntry != nil {
            switch key {
            case .select:
                commitNumber()
                return
            case .menu:
                numberTask?.cancel()
                numberEntry = nil
                numberError = nil
                return
            default: break
            }
        }
        switch key {
        case .guide:
            if screen == .onDemand { backToLibrary() }
            else if screen == .guide { backToLive() }
            else { openGuide() }
        case .lastChannel: tuneLastChannel()
        case .favorite:
            if screen == .onDemand { Task { await onDemand.favorite() } }
            else if screen == .guide, let channel = guide.focusedChannel { toggleFavorite(channel) }
            else if let channel = live.channel { toggleFavorite(channel) }
        case .startOver:
            if screen == .player { run(live.isBehindLive ? .returnToLive : .startOver) }
            else if screen == .onDemand { onDemand.restart() }
        default:
            switch screen {
            case .player: playerKey(key)
            case .guide: guideKey(key)
            case .onDemand: onDemandKey(key)
            default: break
            }
        }
    }

    private func onDemandKey(_ key: RemoteKey) {
        switch key {
        case .menu: backToLibrary()
        case .playPause: onDemand.togglePause()
        case .left: onDemand.skip(-10)
        case .right: onDemand.skip(30)
        default: break
        }
    }

    private func playerKey(_ key: RemoteKey) {
        if bannerVisible, let focus = bannerFocus {
            let actions = bannerActions
            let columns = Self.bannerColumns
            switch key {
            case .left: bannerFocus = max(0, focus - 1)
            case .right: bannerFocus = min(actions.count - 1, focus + 1)
            case .up: if focus >= columns { bannerFocus = focus - columns }
            case .down: if focus < columns, actions.count > columns { bannerFocus = min(actions.count - 1, focus + columns) }
            case .select: run(actions[min(focus, actions.count - 1)])
            case .playPause: live.togglePause()
            default: bannerFocus = nil
            }
            showBanner()
            return
        }
        switch key {
        case .up: channelStep(1)
        case .down: channelStep(-1)
        case .left:
            live.skip(by: -10)
            showBanner()
        case .right:
            live.skip(by: 30)
            showBanner()
        case .select:
            if bannerVisible { bannerFocus = 0 }
            showBanner()
        case .menu: openGuide()
        case .playPause:
            live.togglePause()
            showBanner()
        default: break
        }
    }

    private func keypadKey(_ key: RemoteKey) {
        guard var state = keypad else { return }
        let row = state.focus / 3, column = state.focus % 3
        switch key {
        case .up: if row > 0 { state.focus -= 3 }
        case .down: if row < 3 { state.focus += 3 }
        case .left: if column > 0 { state.focus -= 1 }
        case .right: if column < 2 { state.focus += 1 }
        case .select:
            keypadPress(KeypadState.keys[state.focus])
            return
        case .digit(let digit):
            keypadPress(String(digit))
            return
        case .playPause:
            commitKeypad()
            return
        case .menu:
            closeKeypad()
            return
        default: return
        }
        keypad = state
    }

    private func guideKey(_ key: RemoteKey) {
        let now = Date()
        switch key {
        case .menu:
            backToLive()
            return
        case .playPause:
            openKeypad()
            return
        default: break
        }
        switch guide.cursor.zone {
        case .tabs:
            switch key {
            case .right: guide.tabFocus = min(2, guide.tabFocus + 1)
            case .left: guide.tabFocus = max(0, guide.tabFocus - 1)
            case .down: guide.cursor.zone = .filters
            case .select:
                if guide.tabFocus == 1 { openLibrary() }
                else if guide.tabFocus == 2 { openSettings() }
                else { guide.cursor.zone = .filters }
            default: break
            }
        case .filters:
            let all = filters.map(\.filter)
            let index = all.firstIndex(of: filter) ?? 0
            switch key {
            case .left: if index > 0 { setFilter(all[index - 1]) }
            case .right: if index < all.count - 1 { setFilter(all[index + 1]) }
            case .up:
                guide.tabFocus = 0
                guide.cursor.zone = .tabs
            case .down, .select: if !guide.rows.isEmpty { guide.cursor.zone = .programs }
            default: break
            }
        case .channels, .programs:
            guard let channel = guide.focusedChannel else {
                if key == .up { guide.cursor.zone = .filters }
                return
            }
            switch key {
            case .up: if !guide.moveRow(by: -1) { guide.cursor.zone = .filters }
            case .down: _ = guide.moveRow(by: 1)
            case .left: guide.moveLeft(now: now)
            case .right: guide.moveRight()
            case .select: tune(channel)
            default: break
            }
        }
    }

    /// The guide's top row stops held-up repeats so they don't spill into the filters.
    var guideAtTopRow: Bool { screen == .guide && guide.cursor.zone == .programs && guide.cursor.row == 0 }
}
