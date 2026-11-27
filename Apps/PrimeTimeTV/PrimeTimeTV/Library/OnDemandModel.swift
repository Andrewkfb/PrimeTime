import AVFoundation
import Observation
import PrimeTimeCore

@MainActor @Observable
final class OnDemandModel {
    var home = OnDemandHome(shelves: [])
    var detail: OnDemandDetail?
    var loading = false
    var error: String?
    var playing: OnDemandDetail?
    var upNext: OnDemandItem?
    var showNextPrompt = false
    var paused = false
    var positionSeconds = 0.0
    let player = AVPlayer()
    @ObservationIgnored private(set) lazy var tracks = PlaybackTracks(player: player)
    var onFinished: (() -> Void)?
    var onProgramEnded: (() -> Bool)?

    private var api: APIClient?
    private var queue: [OnDemandItem] = []
    private var policy = AppleTVSettings.AutoPlay.next
    private var sessionID: String?
    private var observers: [Any] = []
    private var playbackRun = 0
    @ObservationIgnored private var progressTask: Task<Void, Never>?
    @ObservationIgnored private var reportTask: Task<Void, Never>?

    init() {
        _ = tracks
        observers.append(NotificationCenter.default.addObserver(forName: AVPlayerItem.didPlayToEndTimeNotification,
                                                                  object: nil, queue: .main) { [weak self] note in
            let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
            MainActor.assumeIsolated {
                guard let self, let id, id == self.player.currentItem.map(ObjectIdentifier.init) else { return }
                let run = self.playbackRun
                Task { await self.ended(item: id, run: run) }
            }
        })
    }

    func load(api: APIClient) async {
        self.api = api
        loading = true
        defer { loading = false }
        do { home = try await api.onDemandHome(); error = nil }
        catch { self.error = error.localizedDescription }
    }

    func clearDetail() { detail = nil }

    func open(_ item: OnDemandItem) async {
        guard let api else { return }
        detail = nil
        loading = true
        defer { loading = false }
        do { detail = try await api.onDemandDetail(item); error = nil }
        catch { self.error = error.localizedDescription }
    }

    func favorite() async {
        guard let detail else { return }
        await favorite(detail.item)
    }

    func favorite(_ item: OnDemandItem) async {
        guard let api else { return }
        do {
            let updated = ["primeCollection", "videoGroup"].contains(item.kind)
                ? try await api.onDemandFavorite(container: item, favorite: !item.favorite)
                : try await api.onDemandFavorite(itemID: item.id, favorite: !item.favorite)
            if detail?.item.id == updated.id && detail?.item.kind == updated.kind { detail?.item = updated }
            await load(api: api)
        } catch { self.error = error.localizedDescription }
    }

    func setNumberedCourse(_ numbered: Bool) async {
        guard let api, let detail, detail.item.kind == "videoGroup" else { return }
        do {
            try await api.setNumberedCourse(groupID: detail.item.id, numbered: numbered)
            self.detail?.numberedCourse = numbered
        } catch { self.error = error.localizedDescription }
    }

    /// The first item may be a container. Resolve its next playable child before starting.
    func start(_ selected: OnDemandItem, fromBeginning: Bool = false, shuffled: Bool = false,
               settings: AppleTVSettings) async -> Bool {
        guard let api else { return false }
        playbackRun += 1
        let run = playbackRun
        do {
            let context = try await api.onDemandDetail(selected)
            guard run == playbackRun else { return false }
            guard let plan = OnDemandPlaybackPlan(context: context, parent: detail, settings: settings, shuffled: shuffled) else { return false }
            let playable = try await api.onDemandDetail(plan.first)
            guard run == playbackRun, playable.streamURL != nil else { return false }
            policy = plan.autoPlay
            queue = plan.remaining
            return await play(playable, fromBeginning: fromBeginning, run: run)
        } catch {
            if run == playbackRun { self.error = error.localizedDescription }
            return false
        }
    }

    private func play(_ detail: OnDemandDetail, fromBeginning: Bool, run: Int) async -> Bool {
        guard let address = detail.streamURL, let url = URL(string: address) else { return false }
        clearPlayback(ended: false)
        playing = detail
        upNext = queue.first
        showNextPrompt = false
        paused = false
        player.replaceCurrentItem(with: AVPlayerItem(url: url))
        let seconds = fromBeginning ? 0 : Double(detail.item.positionTicks) / 10_000_000
        if seconds > 0 { await player.seek(to: CMTime(seconds: seconds, preferredTimescale: 600)) }
        guard run == playbackRun else { return false }
        sessionID = UUID().uuidString
        positionSeconds = seconds
        player.play()
        _ = enqueueReport(.started, positionTicks: Int64(seconds * 10_000_000))
        progressTask = Task { [weak self] in
            var elapsed = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard let self, !Task.isCancelled else { break }
                let time = self.player.currentTime().seconds
                if time.isFinite { self.positionSeconds = time }
                elapsed += 1
                if elapsed % 10 == 0 { await self.report(.progress) }
            }
        }
        return true
    }

    private func report(_ kind: OnDemandPlaybackEvent.Kind) async {
        await enqueueReport(kind)?.value
    }

    private func enqueueReport(_ kind: OnDemandPlaybackEvent.Kind, ended: Bool = false,
                               positionTicks: Int64? = nil) -> Task<Void, Never>? {
        guard let api, let playing, let sessionID else { return nil }
        let seconds = player.currentTime().seconds
        let position = positionTicks ?? (ended ? playing.item.runtimeTicks ?? 0 : Int64(max(0, seconds.isFinite ? seconds : 0) * 10_000_000))
        let event = OnDemandPlaybackEvent(kind: kind, positionTicks: position, paused: paused, ended: ended, sessionID: sessionID)
        let itemID = playing.item.id
        let run = playbackRun
        let previous = reportTask
        let task = Task { [weak self] in
            await previous?.value
            do {
                try await api.onDemandPlayback(itemID: itemID, event: event)
                if self?.playbackRun == run { self?.error = nil }
            } catch {
                if self?.playbackRun == run { self?.error = "Couldn't save watch progress: \(error.localizedDescription)" }
            }
        }
        reportTask = task
        return task
    }

    private func ended(item: ObjectIdentifier, run: Int) async {
        guard run == playbackRun, player.currentItem.map(ObjectIdentifier.init) == item else { return }
        let report = clearPlayback(ended: true)
        if onProgramEnded?() == true { return }
        await report?.value
        guard run == playbackRun else { return }
        guard !queue.isEmpty else { onFinished?(); return }
        switch policy {
        case .next: await playNext()
        case .prompt: showNextPrompt = true
        case .off: onFinished?()
        }
    }

    func playNext() async {
        guard let api, !queue.isEmpty else { return }
        playbackRun += 1
        let run = playbackRun
        let next = queue.removeFirst()
        do {
            let detail = try await api.onDemandDetail(next)
            guard run == playbackRun else { return }
            _ = await play(detail, fromBeginning: false, run: run)
        } catch {
            if run == playbackRun { self.error = error.localizedDescription }
        }
    }

    func stop() {
        playbackRun += 1
        queue.removeAll()
        upNext = nil
        showNextPrompt = false
        clearPlayback(ended: false)
    }

    @discardableResult private func clearPlayback(ended: Bool) -> Task<Void, Never>? {
        progressTask?.cancel()
        progressTask = nil
        let report = enqueueReport(.stopped, ended: ended)
        player.pause()
        player.replaceCurrentItem(with: nil)
        playing = nil
        sessionID = nil
        paused = false
        positionSeconds = 0
        return report
    }

    func togglePause() {
        if paused { player.play() } else { player.pause() }
        paused.toggle()
        Task { await report(.progress) }
    }

    func skip(_ seconds: Double) {
        let current = player.currentTime().seconds
        guard current.isFinite else { return }
        let end = Double(playing?.item.runtimeTicks ?? 0) / 10_000_000
        let target = min(max(0, current + seconds), max(0, end - 1))
        player.seek(to: CMTime(seconds: target, preferredTimescale: 600))
        positionSeconds = target
        Task { await report(.progress) }
    }

    func restart() {
        player.seek(to: .zero)
        positionSeconds = 0
        player.play()
        paused = false
        Task { await report(.progress) }
    }
}
