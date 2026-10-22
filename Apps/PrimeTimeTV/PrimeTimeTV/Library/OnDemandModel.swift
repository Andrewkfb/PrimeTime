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
    var onFinished: (() -> Void)?

    private var api: APIClient?
    private var queue: [OnDemandItem] = []
    private var policy = AppleTVSettings.AutoPlay.next
    private var sessionID: String?
    private var observers: [Any] = []
    @ObservationIgnored private var progressTask: Task<Void, Never>?

    init() {
        observers.append(NotificationCenter.default.addObserver(forName: AVPlayerItem.didPlayToEndTimeNotification,
                                                                  object: nil, queue: .main) { [weak self] note in
            let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
            MainActor.assumeIsolated {
                guard let self, id == self.player.currentItem.map(ObjectIdentifier.init) else { return }
                Task { await self.ended() }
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
        do {
            let context = try await api.onDemandDetail(selected)
            let parentPolicy = detail?.children.contains(where: { $0.id == selected.id }) == true ? detail?.autoPlay : nil
            policy = context.autoPlay ?? parentPolicy ?? settings.autoPlay
            var items = context.children.filter(\.playable)
            if shuffled { items.shuffle() }
            let first: OnDemandItem
            if ["series", "videoGroup", "primeCollection", "jellyfinCollection"].contains(selected.kind) {
                guard let candidate = items.first(where: { $0.id == context.nextItemID }) ?? items.first else { return false }
                first = candidate
            } else {
                first = selected
                if let parent = detail, parent.children.contains(where: { $0.id == selected.id }),
                   !(["primeCollection", "jellyfinCollection"].contains(parent.item.kind) && parent.nextItemID == nil) {
                    items = parent.children.filter { $0.playable &&
                        (selected.kind != "episode" || $0.seasonNumber == selected.seasonNumber) }
                }
            }
            let ordered = Array(items.drop(while: { $0.id != first.id }).dropFirst())
                .filter { selected.kind != "series" || $0.seasonNumber == first.seasonNumber }
            queue = ordered
            let playable = try await api.onDemandDetail(first)
            guard playable.streamURL != nil else { return false }
            await play(playable, fromBeginning: fromBeginning)
            return true
        } catch { self.error = error.localizedDescription; return false }
    }

    private func play(_ detail: OnDemandDetail, fromBeginning: Bool) async {
        guard let api, let address = detail.streamURL, let url = URL(string: address) else { return }
        await stop(ended: false)
        sessionID = UUID().uuidString
        playing = detail
        upNext = queue.first
        showNextPrompt = false
        paused = false
        player.replaceCurrentItem(with: AVPlayerItem(url: url))
        let seconds = fromBeginning ? 0 : Double(detail.item.positionTicks) / 10_000_000
        if seconds > 0 { await player.seek(to: CMTime(seconds: seconds, preferredTimescale: 600)) }
        positionSeconds = seconds
        player.play()
        do {
            try await api.onDemandPlayback(itemID: detail.item.id,
                event: .init(kind: .started, positionTicks: Int64(seconds * 10_000_000), sessionID: sessionID))
            error = nil
        } catch { self.error = "Couldn't save watch progress: \(error.localizedDescription)" }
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
    }

    private func report(_ kind: OnDemandPlaybackEvent.Kind, ended: Bool = false) async {
        guard let api, let playing else { return }
        let position = ended ? playing.item.runtimeTicks ?? 0 : Int64(max(0, player.currentTime().seconds.isFinite ? player.currentTime().seconds : 0) * 10_000_000)
        do {
            try await api.onDemandPlayback(itemID: playing.item.id,
                event: .init(kind: kind, positionTicks: position, paused: paused, ended: ended, sessionID: sessionID))
            error = nil
        } catch { self.error = "Couldn't save watch progress: \(error.localizedDescription)" }
    }

    private func ended() async {
        await report(.stopped, ended: true)
        progressTask?.cancel()
        playing = nil
        sessionID = nil
        player.replaceCurrentItem(with: nil)
        guard !queue.isEmpty else { onFinished?(); return }
        switch policy {
        case .next: await playNext()
        case .prompt: showNextPrompt = true
        case .off: onFinished?()
        }
    }

    func playNext() async {
        guard let api, !queue.isEmpty else { return }
        let next = queue.removeFirst()
        do { await play(try await api.onDemandDetail(next), fromBeginning: false) }
        catch { self.error = error.localizedDescription }
    }

    func stop(ended: Bool) async {
        progressTask?.cancel()
        if playing != nil { await report(.stopped, ended: ended) }
        player.pause()
        player.replaceCurrentItem(with: nil)
        playing = nil
        paused = false
        positionSeconds = 0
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
