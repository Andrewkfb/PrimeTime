// Compile on macOS with the app's PlaybackTracks.swift and the PrimeTimeCore module.
// Arguments: first MP4 (English/French audio + optional/forced English subtitles),
// reordered MP4 (French/English audio), plain MP4 (English audio), and silent video.
import AVFoundation
import Foundation
import PrimeTimeCore

@main
struct AppleTracksProbe {
    @MainActor static func main() async {
        do { try await run() }
        catch {
            FileHandle.standardError.write(Data("FAIL: \(error.localizedDescription)\n".utf8))
            exit(1)
        }
    }

    private static func check(_ condition: Bool, _ message: String) throws {
        if !condition { throw NSError(domain: "AppleTracksProbe", code: 1, userInfo: [NSLocalizedDescriptionKey: message]) }
    }

    @MainActor private static func run() async throws {
        let defaults = UserDefaults.standard
        let keys = ["audioLanguage", "subtitleLanguage"]
        let original = keys.map { defaults.object(forKey: $0) }
        for key in keys { defaults.removeObject(forKey: key) }
        defer { for (key, value) in zip(keys, original) { defaults.set(value, forKey: key) } }
        let player = AVQueuePlayer()
        let tracks = PlaybackTracks(player: player)
        let first = AVPlayerItem(url: URL(fileURLWithPath: CommandLine.arguments[1]))
        let next = AVPlayerItem(url: URL(fileURLWithPath: CommandLine.arguments[2]))
        player.insert(first, after: nil); player.insert(next, after: first)
        await tracks.prepare(first)
        // Let the initial KVO refresh finish before making a choice.
        try await Task.sleep(for: .milliseconds(300))
        let audio = try await first.asset.loadMediaSelectionGroup(for: .audible)!
        let french = MediaLanguage.preferredIndex(for: "fr", in: audio.options.map(\.extendedLanguageTag))!
        guard tracks.audio.count == 2 && tracks.subtitles.count >= 2 else {
            throw NSError(domain: "AppleTracksProbe", code: 1, userInfo: [NSLocalizedDescriptionKey:
                "Fixture tracks not exposed: audio=\(tracks.audio.map(\.title)), subtitles=\(tracks.subtitles.map(\.title)), loading=\(tracks.loading), unavailable=\(tracks.unavailable)"])
        }
        tracks.choose(french, audio: true)
        try await Task.sleep(for: .milliseconds(200))
        try check(first.currentMediaSelection.selectedMediaOption(in: audio) == audio.options[french], "Manual audio was lost")
        let demandItem = AVPlayerItem(url: URL(fileURLWithPath: CommandLine.arguments[1]))
        let demandPlayer = AVPlayer(playerItem: demandItem)
        let demandTracks = PlaybackTracks(player: demandPlayer)
        await demandTracks.prepare(demandItem)
        try await Task.sleep(for: .milliseconds(200))
        try check(demandTracks.audioPreference != nil, "On-demand player did not share the local preference")
        demandTracks.choose(nil, audio: true)
        try await Task.sleep(for: .milliseconds(200))
        try check(tracks.audioPreference == nil, "Reset in on-demand did not reach live playback")
        tracks.choose(french, audio: true)
        await tracks.prepare(next)
        let nextAudio = try await next.asset.loadMediaSelectionGroup(for: .audible)!
        let nextFrench = MediaLanguage.preferredIndex(for: "fr", in: nextAudio.options.map(\.extendedLanguageTag))!
        try check(nextFrench != french, "The fixture must reorder audio tracks")
        try check(next.currentMediaSelection.selectedMediaOption(in: nextAudio) == nextAudio.options[nextFrench], "Queued language was not reapplied")
        let captions = try await first.asset.loadMediaSelectionGroup(for: .legible)!
        let optional = captions.options.firstIndex { !$0.hasMediaCharacteristic(.containsOnlyForcedSubtitles) }!
        tracks.choose(optional, audio: false)
        try await Task.sleep(for: .milliseconds(200))
        try check(first.currentMediaSelection.selectedMediaOption(in: captions) == captions.options[optional], "Manual subtitle choice was lost")
        // Off must suppress optional captions. The French audio has no matching forced English track.
        tracks.choose(nil, audio: false, off: true)
        try check(first.currentMediaSelection.selectedMediaOption(in: captions) == nil, "Optional subtitles remained enabled")
        let english = MediaLanguage.preferredIndex(for: "en", in: audio.options.map(\.extendedLanguageTag))!
        tracks.choose(english, audio: true)
        try await Task.sleep(for: .milliseconds(200))
        let forced = first.currentMediaSelection.selectedMediaOption(in: captions)
        try check(forced?.hasMediaCharacteristic(.containsOnlyForcedSubtitles) == true, "Forced English subtitles were suppressed")
        tracks.choose(french, audio: true)
        player.advanceToNextItem()
        await tracks.prepare(next)
        try check(next.currentMediaSelection.selectedMediaOption(in: nextAudio) == nextAudio.options[nextFrench], "Language lost at handoff")
        let remembered = defaults.string(forKey: keys[0])
        tracks.choose(english, audio: true, forItem: ObjectIdentifier(first))
        try check(defaults.string(forKey: keys[0]) == remembered, "Stale picker action changed the next item's language")
        // Replacing the item models a retune/Start Over; missing language returns to device selection.
        let plain = AVPlayerItem(url: URL(fileURLWithPath: CommandLine.arguments[3]))
        player.removeAllItems(); player.insert(plain, after: nil)
        await tracks.prepare(plain)
        try await Task.sleep(for: .milliseconds(300))
        // AVFoundation may omit a selection group entirely for a single audio track.
        // New OS releases may also expose a system-generated transcription track.
        try check(tracks.audio.count <= 1 && tracks.subtitles.allSatisfy { !$0.title.contains("Forced") },
                  "Plain asset did not clear stale options: audio=\(tracks.audio.map(\.title)), subtitles=\(tracks.subtitles.map(\.title)), loading=\(tracks.loading)")
        if let plainAudio = try await plain.asset.loadMediaSelectionGroup(for: .audible) {
            try check(plain.currentMediaSelection.selectedMediaOption(in: plainAudio) != nil, "Missing language disabled audio")
        }
        let audioTracks = try await plain.asset.loadTracks(withMediaType: .audio)
        try check(audioTracks.count == 1 && defaults.string(forKey: keys[0]) != nil, "Missing language erased preference or audio")
        tracks.choose(nil, audio: true); tracks.choose(nil, audio: false)
        try check(defaults.string(forKey: keys[0]) == nil && defaults.string(forKey: keys[1]) == nil, "Device reset did not clear preferences")
        let silent = AVPlayerItem(url: URL(fileURLWithPath: CommandLine.arguments[4]))
        player.removeAllItems(); player.insert(silent, after: nil)
        await tracks.prepare(silent)
        try await Task.sleep(for: .milliseconds(300))
        try check(tracks.audio.isEmpty && tracks.subtitles.isEmpty, "Empty asset retained choices")
        print("PASS: actual AVFoundation manual choice, queued reorder, forced-only subtitles, handoff, empty options, device reset")
    }
}
