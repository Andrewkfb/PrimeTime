import AVFoundation
import Observation
import PrimeTimeCore
import SwiftUI

/// Local to this TV, shared by live and on-demand players. No server preference or stream IDs.
@MainActor
private enum TrackPreferences {
    static let changed = Notification.Name("PrimeTimeTrackPreferencesChanged")
    static var audio: String? { UserDefaults.standard.string(forKey: "audioLanguage") }
    static var subtitles: String? { UserDefaults.standard.string(forKey: "subtitleLanguage") }
    static func save(_ value: String?, audio: Bool, source: PlaybackTracks) {
        UserDefaults.standard.set(value, forKey: audio ? "audioLanguage" : "subtitleLanguage")
        NotificationCenter.default.post(name: changed, object: source, userInfo: ["audio": audio])
    }
}

@MainActor @Observable
final class PlaybackTracks {
    struct Option: Identifiable {
        let id: Int
        let itemID: ObjectIdentifier
        let title: String
        let selected: Bool
    }
    private(set) var audio: [Option] = []
    private(set) var subtitles: [Option] = []
    private(set) var audioPreference: String? = TrackPreferences.audio
    private(set) var subtitlePreference: String? = TrackPreferences.subtitles
    private(set) var loading = false
    private(set) var unavailable = false
    @ObservationIgnored private let player: AVPlayer
    @ObservationIgnored private var observation: NSKeyValueObservation?
    @ObservationIgnored private var observers: [NSObjectProtocol] = []
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private weak var displayedItem: AVPlayerItem?
    @ObservationIgnored private var audioGroup: AVMediaSelectionGroup?
    @ObservationIgnored private var subtitleGroup: AVMediaSelectionGroup?
    @ObservationIgnored private var exactAudio: (AVPlayerItem, AVMediaSelectionOption)?
    @ObservationIgnored private var exactSubtitle: (AVPlayerItem, AVMediaSelectionOption)?

    init(player: AVPlayer) {
        self.player = player
        player.appliesMediaSelectionCriteriaAutomatically = true
        observation = player.observe(\.currentItem, options: [.initial, .new]) { [weak self] _, _ in
            Task { @MainActor in self?.reload() }
        }
        for name in [TrackPreferences.changed, AVPlayerItem.newAccessLogEntryNotification] {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
                let changedAudio = note.userInfo?["audio"] as? Bool
                MainActor.assumeIsolated {
                    guard let self else { return }
                    if name == TrackPreferences.changed {
                        if id != ObjectIdentifier(self) {
                            if changedAudio == true { self.exactAudio = nil }
                            else { self.exactSubtitle = nil }
                        }
                        self.audioPreference = TrackPreferences.audio
                        self.subtitlePreference = TrackPreferences.subtitles
                        // Includes the already-prepared next airing, without rebuilding or seeking the queue.
                        for item in (self.player as? AVQueuePlayer)?.items() ?? [self.player.currentItem].compactMap({ $0 }) {
                            Task { await self.prepare(item) }
                        }
                    } else if id == self.player.currentItem.map(ObjectIdentifier.init) { self.reload() }
                }
            })
        }
        observers.append(NotificationCenter.default.addObserver(forName: AVPlayerItem.mediaSelectionDidChangeNotification,
                                                                object: nil, queue: .main) { [weak self] note in
            let id = (note.object as AnyObject?).map(ObjectIdentifier.init)
            MainActor.assumeIsolated {
                guard let self, let item = self.displayedItem, id == ObjectIdentifier(item) else { return }
                self.updateOptions(item)
            }
        })
    }

    func reload() {
        task?.cancel()
        if displayedItem !== player.currentItem {
            displayedItem = nil; audioGroup = nil; subtitleGroup = nil
            audio = []; subtitles = []
        }
        unavailable = false
        // Exact options are valid only for that item, never for the next file.
        if exactAudio?.0 !== player.currentItem { exactAudio = nil }
        if exactSubtitle?.0 !== player.currentItem { exactSubtitle = nil }
        guard let item = player.currentItem else { loading = false; return }
        loading = true
        task = Task { await prepare(item) }
    }

    /// Called for queued items too, so their language is selected before the handoff.
    func prepare(_ item: AVPlayerItem) async {
        do {
            let audible = try await item.asset.loadMediaSelectionGroup(for: .audible)
            let legible = try await item.asset.loadMediaSelectionGroup(for: .legible)
            guard !Task.isCancelled,
                  item === player.currentItem || (player as? AVQueuePlayer)?.items().contains(where: { $0 === item }) == true else { return }
            apply(item, group: audible, preference: TrackPreferences.audio, audio: true)
            let selectedAudio = audible.flatMap { item.currentMediaSelection.selectedMediaOption(in: $0) }.flatMap(language)
            apply(item, group: legible, preference: TrackPreferences.subtitles, audio: false, audioLanguage: selectedAudio)
            if item === player.currentItem {
                displayedItem = item; audioGroup = audible; subtitleGroup = legible
                loading = false; unavailable = false
                updateOptions(item)
            }
        } catch {
            if !Task.isCancelled, item === player.currentItem { loading = false; unavailable = true }
        }
    }

    private func apply(_ item: AVPlayerItem, group: AVMediaSelectionGroup?, preference: String?, audio: Bool, audioLanguage: String? = nil) {
        guard let group else { return }
        let options = playable(group)
        let exact = audio ? exactAudio : exactSubtitle
        if let exact, exact.0 === item, options.contains(exact.1), language(exact.1) == preference {
            item.select(exact.1, in: group)
            return
        }
        if !audio, preference == "off" {
            // Optional subtitles off still allows forced narrative in the selected audio language.
            let forced = options.filter { $0.hasMediaCharacteristic(.containsOnlyForcedSubtitles) }
            let currentAudio = audioLanguage ?? audioGroup.flatMap { item.currentMediaSelection.selectedMediaOption(in: $0) }.flatMap(language)
            let preferred = currentAudio ?? TrackPreferences.audio ?? Locale.preferredLanguages.first
            if let index = MediaLanguage.preferredIndex(for: preferred, in: forced.map(language)) {
                item.select(forced[index], in: group)
            } else if group.allowsEmptySelection { item.select(nil, in: group) }
            else { item.selectMediaOptionAutomatically(in: group) }
        } else if let preference {
            if let index = MediaLanguage.preferredIndex(for: preference, in: options.map(language)) {
                item.select(options[index], in: group)
            } else { item.selectMediaOptionAutomatically(in: group) }
        } else { item.selectMediaOptionAutomatically(in: group) }
    }

    private func playable(_ group: AVMediaSelectionGroup) -> [AVMediaSelectionOption] {
        AVMediaSelectionGroup.playableMediaSelectionOptions(from: group.options)
    }

    private func language(_ option: AVMediaSelectionOption) -> String? {
        guard let tag = option.extendedLanguageTag ?? option.locale?.identifier,
              !["und", "zxx", ""].contains(tag.lowercased().replacingOccurrences(of: "_", with: "-").components(separatedBy: "-")[0]) else { return nil }
        return tag
    }

    private func updateOptions(_ item: AVPlayerItem) {
        func options(_ group: AVMediaSelectionGroup?) -> [Option] {
            guard let group else { return [] }
            let selected = item.currentMediaSelection.selectedMediaOption(in: group)
            return playable(group).enumerated().map { index, option in
                let forced = option.hasMediaCharacteristic(.containsOnlyForcedSubtitles) && !option.displayName.localizedCaseInsensitiveContains("forced") ? " · Forced" : ""
                return Option(id: index, itemID: ObjectIdentifier(item), title: option.displayName + forced, selected: option == selected)
            }
        }
        audio = options(audioGroup); subtitles = options(subtitleGroup)
    }

    func choose(_ index: Int?, audio: Bool, off: Bool = false, forItem itemID: ObjectIdentifier? = nil) {
        guard let item = displayedItem, item === player.currentItem else { reload(); return }
        guard itemID == nil || itemID == ObjectIdentifier(item) else { reload(); return }
        let group = audio ? audioGroup : subtitleGroup
        if let index, let group, playable(group).indices.contains(index) {
            let option = playable(group)[index]
            if audio { exactAudio = (item, option) } else { exactSubtitle = (item, option) }
            TrackPreferences.save(language(option), audio: audio, source: self)
            // An untagged option works for this asset only; the next uses device preferences.
            item.select(option, in: group)
        } else {
            if audio { exactAudio = nil } else { exactSubtitle = nil }
            TrackPreferences.save(off ? "off" : nil, audio: audio, source: self)
            apply(item, group: group, preference: off ? "off" : nil, audio: audio)
        }
        updateOptions(item)
    }
}

struct PlaybackTracksView: View {
    let tracks: PlaybackTracks
    let close: () -> Void

    var body: some View {
        NavigationStack {
            List {
                Section("Audio") {
                    Button(tracks.audioPreference == nil ? "✓ Device preferences" : "Device preferences") { tracks.choose(nil, audio: true) }
                    ForEach(tracks.audio) { option in
                        Button((option.selected ? "✓ " : "") + option.title) { tracks.choose(option.id, audio: true, forItem: option.itemID) }
                    }
                    if tracks.audio.isEmpty { Text("No selectable audio tracks").foregroundStyle(.secondary) }
                }
                Section("Subtitles and captions") {
                    Button(tracks.subtitlePreference == nil ? "✓ Device preferences" : "Device preferences") { tracks.choose(nil, audio: false) }
                    Button(tracks.subtitlePreference == "off" ? "✓ Optional subtitles off" : "Optional subtitles off") { tracks.choose(nil, audio: false, off: true) }
                    ForEach(tracks.subtitles) { option in
                        Button((option.selected ? "✓ " : "") + option.title) { tracks.choose(option.id, audio: false, forItem: option.itemID) }
                    }
                    if tracks.subtitles.isEmpty { Text("No selectable subtitle tracks").foregroundStyle(.secondary) }
                }
                if tracks.loading { ProgressView("Loading tracks…") }
                if tracks.unavailable { Text("Track options could not be loaded. Close and try again.") }
                Text("Language choices stay on this TV and apply to the next item when available. Otherwise, device preferences apply. Forced subtitles may still appear.")
                    .font(.caption).foregroundStyle(.secondary)
                Button("Done", action: close)
            }
            .navigationTitle("Playback")
        }
        .onAppear { tracks.reload() }
        .onExitCommand(perform: close)
    }
}
