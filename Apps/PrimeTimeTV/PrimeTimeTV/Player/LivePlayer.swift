import AVFoundation
import MediaPlayer
import Observation
import PrimeTimeCore

/// Plays one channel's schedule: each airing is its Jellyfin direct-play MP4, started at the live offset
/// (`now - start`) and followed by the next airing in an `AVQueuePlayer`. Pause, skips and Start Over move
/// the play position back along today's playout; it never goes past live.
@MainActor @Observable
final class LivePlayer {
    enum Status: Equatable {
        case idle
        case tuning
        case playing
        /// Nothing is scheduled now; `next` is the next airing, if any.
        case offAir(next: Airing?)
        /// The airing's file wouldn't play. The channel comes back with the next airing.
        case unavailable(Airing)
        /// Provider/credential availability is transient; retry without flagging a media file.
        case playbackUnavailable
        /// PrimeTime couldn't be reached. Retries on its own.
        case failed(String)
    }

    /// Behind live by more than this shows the Return to Live pill.
    static let liveTolerance = LivePlaybackRules.liveTolerance

    let player = AVQueuePlayer()
    @ObservationIgnored private(set) lazy var tracks = PlaybackTracks(player: player)
    private(set) var channel: ChannelSummary?
    private(set) var status = Status.idle
    /// The airing on screen (behind live, this isn't what's on now).
    private(set) var current: Airing?
    private(set) var isPaused = false
    /// The schedule time on screen.
    private(set) var position: Date?
    /// Refreshed with the position, so views that show times stay in step.
    private(set) var clock = Date()
    /// Video is moving (the static transition waits for it).
    private(set) var hasPicture = false

    var behind: TimeInterval {
        guard let position else { return 0 }
        return max(0, clock.timeIntervalSince(position))
    }

    var isBehindLive: Bool { isPaused || behind > Self.liveTolerance }

    func isWatchingFromStart(_ airing: Airing) -> Bool { watched.isWatchingFromStart(airing) }

    /// The airing after the one on screen, for Up Next.
    var next: Airing? { current.flatMap { timeline.next(after: $0) } }

    var onAiringChanged: ((Airing) -> Void)?
    var onProgramEnded: (() -> Void)?
    var stopsAfterProgram = false {
        didSet { updateItemEndAction() }
    }
    var hasScheduledProgram: Bool {
        guard let current else { return false }
        return (current.airingKind ?? "program") == "program"
    }
    /// The airing was seen from its start to its end.
    var onWatched: ((Airing) -> Void)?
    var onProblem: ((Airing, String) -> Void)?

    private var api: APIClient?
    private var timeline = ChannelTimeline([])
    private var airings: [ObjectIdentifier: Airing] = [:]
    private var watched = WatchedTracker()
    private var generation = 0
    private var pausedAt: Date?
    private var loopClock: LoopPlaybackClock?
    private var offAirUntil: Date?
    private var retry: Task<Void, Never>?
    private var extending = false
    private var preparingNext: ObjectIdentifier?
    /// An airing is loading and seeking; the clock leaves the queue alone until it's done.
    private var loading = false
    private var lastLiveCheck = Date.distantPast
    private var checkingLive = false
    @ObservationIgnored private var observers: [Any] = []
    @ObservationIgnored private var clockTask: Task<Void, Never>?
    @ObservationIgnored private var keyValueObservations: [NSKeyValueObservation] = []

    init() {
        _ = tracks
        player.actionAtItemEnd = .advance
        // A plain timer rather than a periodic time observer, which stops while paused (the
        // Return to Live counter keeps counting then).
        clockTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(500))
                self?.tick()
            }
        }
        keyValueObservations.append(player.observe(\.timeControlStatus) { [weak self] _, _ in
            Task { @MainActor in self?.tick() }
        })
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: AVPlayerItem.didPlayToEndTimeNotification, object: nil, queue: .main) { [weak self] note in
            let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
            MainActor.assumeIsolated { self?.itemEnded(id) }
        })
        observers.append(center.addObserver(forName: AVPlayerItem.failedToPlayToEndTimeNotification, object: nil, queue: .main) { [weak self] note in
            let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
            let error = note.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error
            MainActor.assumeIsolated { self?.itemFailed(id, error: error) }
        })
    }

    // MARK: Tuning

    func tune(_ channel: ChannelSummary, api: APIClient) {
        self.api = api
        self.channel = channel
        isPaused = false
        pausedAt = nil
        watched.reset()
        restart(at: nil, status: .tuning)
    }

    /// Updates the channel's details (a favorite or rename) without retuning.
    func update(_ channel: ChannelSummary) {
        if channel.id == self.channel?.id { self.channel = channel }
    }

    func stop() {
        generation += 1
        retry?.cancel()
        clearQueue()
        channel = nil
        current = nil
        position = nil
        status = .idle
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    /// Reloads the channel's airings, then plays from `target` (nil is live).
    private func restart(at target: Date?, status newStatus: Status) {
        generation += 1
        let run = generation
        retry?.cancel()
        clearQueue()
        loading = false
        current = nil
        position = nil
        status = newStatus
        Task { await load(run: run, at: target) }
    }

    private func load(run: Int, at target: Date?) async {
        guard let api, let channel else { return }
        do {
            let now = Date()
            // From local midnight: rewinding reaches back into today's playout.
            let guide = try await api.guide(from: min(Calendar.current.startOfDay(for: now), target ?? now), to: now.addingTimeInterval(4 * 3600),
                                            numbers: channel.number...channel.number, raw: true)
            guard run == generation else { return }
            timeline = ChannelTimeline(guide.channels.first { $0.channel.id == channel.id }?.airings ?? [])
            await play(at: target, run: run)
        } catch {
            guard run == generation else { return }
            status = .failed("Can't reach PrimeTime. Trying again…")
            schedule(after: 10, run: run) { $0.restart(at: target, status: $0.status) }
        }
    }

    /// Starts the airing at `target` (nil is live) from the right offset and queues the next one.
    private func play(at target: Date?, run: Int) async {
        loading = true
        defer { if run == generation { loading = false } }
        let aim = target ?? Date()
        guard let airing = timeline.airing(at: aim) else {
            let next = timeline.upcoming(from: aim)
            clearQueue()
            current = nil
            status = .offAir(next: next)
            beginGap(at: aim, until: next?.start ?? aim.addingTimeInterval(60))
            return
        }
        clearQueue()
        if airing.airingKind == "offAir" {
            current = airing
            status = .offAir(next: timeline.next(after: airing))
            beginGap(at: aim, until: airing.end)
            return
        }
        if airing.airingKind == "live" {
            guard let api, let channel else { return }
            do {
                // Streamlink URLs expire, so resolve on each tune instead of storing one in the guide.
                let url = try await api.liveStream(channelID: channel.id)
                guard run == generation else { return }
                let item = AVPlayerItem(asset: AVURLAsset(url: url))
                item.preferredForwardBufferDuration = 8
                airings[ObjectIdentifier(item)] = airing
                player.insert(item, after: nil)
                Task { await tracks.prepare(item) }
                current = airing
                position = Date()
                pausedAt = nil
                isPaused = false
                status = .playing
                player.play()
                onAiringChanged?(airing)
                updateNowPlaying()
            } catch {
                guard run == generation else { return }
                failed(airing, message: "The live stream could not be opened.", run: run)
            }
            return
        }
        guard let item = makeItem(airing) else {
            position = aim
            failed(airing, message: "Playback unavailable. Check Jellyfin and its non-admin playback credential in web Settings. Retrying…", run: run, temporary: true)
            return
        }
        player.insert(item, after: nil)
        do {
            // Loading the duration surfaces a missing file (Jellyfin's 404) before seeking.
            _ = try await item.asset.load(.duration)
        } catch {
            guard run == generation else { return }
            position = aim
            failed(airing, message: error.localizedDescription, run: run, temporary: transient(error, item: item))
            return
        }
        guard run == generation else { return }
        // Live is measured after loading, so the time it took isn't lost.
        let start = target ?? Date()
        guard let offset = LivePlaybackRules.tuneInOffset(for: airing, at: start) else {
            // Loading may have taken us past this airing's end. Select the current airing again.
            await play(at: target, run: run)
            return
        }
        let tolerance = CMTime(seconds: 0.5, preferredTimescale: 600)
        _ = await player.seek(to: CMTime(seconds: offset, preferredTimescale: 600), toleranceBefore: tolerance, toleranceAfter: tolerance)
        guard run == generation else { return }
        current = airing
        configureLoop(airing, at: start)
        position = start
        pausedAt = isPaused ? start : nil
        watched.began(airing, at: start)
        status = .playing
        if !isPaused { player.play() }
        topUpQueue()
        onAiringChanged?(airing)
        updateNowPlaying()
    }

    // MARK: Pause, skips and Start Over

    func togglePause() {
        guard status == .playing || offAirUntil != nil else { return }
        if isPaused {
            isPaused = false
            pausedAt = nil
            loopClock?.resume(at: Date())
            player.play()
        } else {
            isPaused = true
            loopClock?.pause(at: Date())
            if let loopClock { position = loopClock.position(at: Date()) }
            pausedAt = position
            player.pause()
        }
        tick()
        updateNowPlaying()
    }

    /// Moves the play position by `seconds` (−10 or +30 from the remote), within today's playout and never past live.
    func skip(by seconds: TimeInterval) {
        if current?.airingKind == "live" {
            guard let range = player.currentItem?.seekableTimeRanges.last?.timeRangeValue else { return }
            let current = player.currentTime().seconds
            let target = min(range.end.seconds, max(range.start.seconds, current + seconds))
            guard target.isFinite else { return }
            player.seek(to: CMTime(seconds: target, preferredTimescale: 600))
            position = (position ?? Date()).addingTimeInterval(target - current)
            return
        }
        guard let position else { return }
        seek(to: position.addingTimeInterval(seconds))
    }

    func startOver() {
        guard let current else { return }
        if current.airingKind == "live" { return }
        watched.startedOver(current)
        seek(to: current.start)
    }

    func returnToLive() {
        isPaused = false
        pausedAt = nil
        guard status == .playing else { restart(at: nil, status: .tuning); return }
        if current?.airingKind == "live" { restart(at: nil, status: .tuning); return }
        seek(to: Date())
    }

    /// Back from the background: tvOS may have paused the video, so tune in again at live
    /// unless the viewer had paused it.
    func resumeAfterBackground() {
        guard let channel, let api, !isPaused else { return }
        tune(channel, api: api)
    }

    private func seek(to requested: Date) {
        if offAirUntil != nil {
            let target = min(requested, Date())
            restart(at: target >= Date().addingTimeInterval(-Self.liveTolerance) ? nil : target, status: .tuning)
            return
        }
        guard status == .playing, let current else { return }
        if current.airingKind == "live" { return }
        let now = Date()
        let seek = LivePlaybackRules.seekTarget(requested: requested,
                                               earliest: timeline.airings.first?.start ?? current.start, now: now)
        let target = seek.date, live = seek.isLive
        if target >= current.start, target < current.end {
            let tolerance = CMTime(seconds: 0.25, preferredTimescale: 600)
            player.seek(to: CMTime(seconds: current.mediaOffset(at: target), preferredTimescale: 600),
                        toleranceBefore: tolerance, toleranceAfter: tolerance)
            position = target
            if current.loop == true { configureLoop(current, at: target) }
            if isPaused { pausedAt = target } else { player.play() }
            if live, isPaused { togglePause() }
            tick()
            updateNowPlaying()
        } else {
            // Another airing: rebuild the queue from it, keeping pause.
            generation += 1
            let run = generation
            Task { await play(at: live ? nil : target, run: run) }
        }
    }

    // MARK: The queue

    private func makeItem(_ airing: Airing) -> AVPlayerItem? {
        guard let text = airing.streamURL, let url = URL(string: text) else { return nil }
        let item = AVPlayerItem(asset: AVURLAsset(url: url))
        item.preferredForwardBufferDuration = 8
        if let outPoint = airing.outPoint { item.forwardPlaybackEndTime = CMTime(seconds: outPoint, preferredTimescale: 600) }
        airings[ObjectIdentifier(item)] = airing
        Task { await tracks.prepare(item) }
        return item
    }

    private func clearQueue() {
        player.pause()
        player.removeAllItems()
        airings = [:]
        preparingNext = nil
        hasPicture = false
        loopClock = nil
        offAirUntil = nil
        player.actionAtItemEnd = .advance
    }

    /// Keeps the next airing queued so the handoff is seamless, fetching more of the schedule when needed.
    private func topUpQueue() {
        let items = player.items()
        guard let last = items.last, let airing = airings[ObjectIdentifier(last)] else { return }
        switch LivePlaybackRules.queueAction(timeline: timeline, after: airing,
                                            queuedCount: items.count, preparingNext: preparingNext != nil) {
        case .append(let next):
            if let item = makeItem(next) {
                if let point = next.inPoint, point > 0 {
                    let run = generation, id = ObjectIdentifier(item)
                    preparingNext = id
                    Task {
                        defer { if preparingNext == id { preparingNext = nil } }
                        _ = await item.seek(to: CMTime(seconds: point, preferredTimescale: 600))
                        guard run == generation, player.items().last === last, player.canInsert(item, after: last) else { return }
                        player.insert(item, after: last)
                    }
                } else { player.insert(item, after: last) }
            }
        case .extendTimeline:
            extendTimeline()
        case .wait:
            break
        }
    }

    private func extendTimeline() {
        guard !extending, let api, let channel, let last = timeline.airings.last else { return }
        extending = true
        let run = generation
        Task {
            defer { extending = false }
            guard let guide = try? await api.guide(from: last.start, to: max(last.end, Date()).addingTimeInterval(4 * 3600),
                                                   numbers: channel.number...channel.number, raw: true),
                  run == generation else { return }
            timeline.merge(guide.channels.first { $0.channel.id == channel.id }?.airings ?? [])
            topUpQueue()
        }
    }

    private func tick() {
        clock = Date()
        checkLiveChange()
        if let until = offAirUntil, let loopClock, !loading {
            position = loopClock.position(at: clock)
            if position! >= until {
                let delayed = isBehindLive
                restart(at: delayed ? until : nil, status: .tuning)
            }
            return
        }
        guard status == .playing, !loading else { return }
        guard let item = player.currentItem, let airing = airings[ObjectIdentifier(item)] else {
            if player.items().isEmpty {
                let target = current.flatMap { LivePlaybackRules.boundaryTarget(after: $0, position: position, paused: isPaused, now: clock) }
                restart(at: target, status: .tuning)
            }
            return
        }
        if item.status == .failed {
            failed(airing, message: "Playback unavailable. Retrying…", run: generation, temporary: transient(item.error, item: item))
            return
        }
        if airing.id != current?.id { advanced(to: airing) }
        if let pausedAt {
            position = pausedAt
        } else if airing.loop == true, let loopClock {
            position = loopClock.position(at: clock)
            if LivePlaybackRules.endAction(for: airing, at: position!) == .advance {
                player.actionAtItemEnd = .advance
                if player.items().count > 1 { player.advanceToNextItem(); if let next = player.currentItem.flatMap({ airings[ObjectIdentifier($0)] }) { advanced(to: next) } }
                else { restart(at: isBehindLive ? airing.end : nil, status: .tuning) }
                return
            }
        } else if airing.airingKind == "live" {
            if let pausedAt { position = pausedAt }
            else if let range = item.seekableTimeRanges.last?.timeRangeValue,
                    range.end.seconds.isFinite, item.currentTime().seconds.isFinite {
                position = clock.addingTimeInterval(-max(0, range.end.seconds - item.currentTime().seconds))
            } else { position = clock }
        } else {
            if let mapped = LivePlaybackRules.position(for: airing, mediaSeconds: item.currentTime().seconds) { position = mapped }
        }
        hasPicture = player.timeControlStatus == .playing || (isPaused && item.status == .readyToPlay)
    }

    /// The queue moved on to the next airing.
    private func advanced(to airing: Airing) {
        current = airing
        configureLoop(airing, at: airing.start)
        watched.began(airing, at: airing.start)
        topUpQueue()
        onAiringChanged?(airing)
        updateNowPlaying()
        // Back-to-back files drift from the clock only if a runtime was wrong; correct big drifts at live.
        if !isBehindLive, let seconds = player.currentItem?.currentTime().seconds, seconds.isFinite {
            let drift = Date().timeIntervalSince(airing.start) - (seconds - (airing.inPoint ?? 0))
            if abs(drift) > 10 { seek(to: Date()) }
        }
    }

    private func itemEnded(_ id: ObjectIdentifier?) {
        guard let id, let airing = airings[id] else { return }
        if airing.loop == true, current?.id == airing.id {
            if case .repeatFrom(let point) = LivePlaybackRules.endAction(for: airing, at: position ?? Date()) {
                player.seek(to: CMTime(seconds: point, preferredTimescale: 600))
                if !isPaused { player.play() }
            }
            return
        }
        if watched.finished(airing) { onWatched?(airing) }
        if stopsAfterProgram, current?.id == airing.id, hasScheduledProgram { onProgramEnded?() }
    }

    private func configureLoop(_ airing: Airing, at position: Date) {
        loopClock = airing.loop == true ? LoopPlaybackClock(position: position, now: Date()) : nil
        if isPaused { loopClock?.pause(at: Date()) }
        updateItemEndAction()
    }

    private func updateItemEndAction() {
        if loopClock != nil { player.actionAtItemEnd = .none }
        else { player.actionAtItemEnd = stopsAfterProgram && hasScheduledProgram ? .pause : .advance }
    }

    private func itemFailed(_ id: ObjectIdentifier?, error: Error?) {
        guard let id, let airing = airings[id] else { return }
        failed(airing, message: "Playback unavailable. Check Jellyfin and the network. Retrying…", run: generation,
               temporary: transient(error, item: player.items().first { ObjectIdentifier($0) == id }))
    }

    private func beginGap(at start: Date, until end: Date) {
        position = start
        offAirUntil = end
        loopClock = LoopPlaybackClock(position: start, now: Date())
        pausedAt = isPaused ? start : nil
        if isPaused { loopClock?.pause(at: Date()) }
    }

    private func transient(_ error: Error?, item: AVPlayerItem?) -> Bool {
        if let status = item?.errorLog()?.events.last?.errorStatusCode {
            if [404, 410].contains(status) { return false }
            if [401, 403].contains(status) || status >= 500 { return true }
        }
        guard let error = error as NSError? else { return false }
        if error.domain == NSURLErrorDomain { return error.code != NSURLErrorFileDoesNotExist && error.code != NSURLErrorResourceUnavailable }
        if error.domain == AVFoundationErrorDomain && error.code == AVError.contentIsNotAuthorized.rawValue { return true }
        return (error.userInfo[NSUnderlyingErrorKey] as? NSError).map { transient($0, item: nil) } ?? false
    }

    private func failed(_ airing: Airing, message: String, run: Int, temporary: Bool = false) {
        guard run == generation else { return }
        let target = isBehindLive ? position : nil
        generation += 1
        let next = generation
        clearQueue()
        watched.reset()
        current = airing
        status = temporary ? .playbackUnavailable : .unavailable(airing)
        if !temporary { onProblem?(airing, message) }
        schedule(after: temporary || airing.airingKind == "live" ? LivePlaybackRules.availabilityRetrySeconds : max(1, airing.end.timeIntervalSinceNow), run: next) {
            $0.restart(at: temporary ? target : nil, status: .tuning)
        }
    }

    private func checkLiveChange() {
        guard let api, let channel, status != .tuning, status != .idle,
              !checkingLive, clock.timeIntervalSince(lastLiveCheck) >= 60 else { return }
        lastLiveCheck = clock
        checkingLive = true
        Task {
            defer { checkingLive = false }
            guard let response = try? await api.now(channelID: channel.id), self.channel?.id == channel.id else { return }
            let serverLive = response.current?.airingKind == "live"
            let playerLive = current?.airingKind == "live"
            if serverLive != playerLive { restart(at: nil, status: .tuning) }
        }
    }

    private func schedule(after seconds: TimeInterval, run: Int, _ action: @escaping @MainActor (LivePlayer) -> Void) {
        retry?.cancel()
        retry = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled, let self, run == self.generation else { return }
            action(self)
        }
    }

    // MARK: Now Playing

    private func updateNowPlaying() {
        guard let current, let channel else { return }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: current.title,
            MPMediaItemPropertyArtist: "\(channel.number) \(channel.name)",
            MPNowPlayingInfoPropertyPlaybackRate: isPaused ? 0.0 : 1.0,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.video.rawValue,
        ]
        if current.airingKind != "live" {
            info[MPMediaItemPropertyPlaybackDuration] = current.end.timeIntervalSince(current.start)
            if let position { info[MPNowPlayingInfoPropertyElapsedPlaybackTime] = position.timeIntervalSince(current.start) }
        }
        if let subtitle = current.subtitle { info[MPMediaItemPropertyAlbumTitle] = subtitle }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }
}
