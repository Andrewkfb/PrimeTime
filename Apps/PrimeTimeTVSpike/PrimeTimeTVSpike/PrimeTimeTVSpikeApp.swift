import SwiftUI
import AVKit

@main
struct PrimeTimeTVSpikeApp: App {
    var body: some Scene { WindowGroup { SpikeView() } }
}

struct SpikeView: View {
    @StateObject private var playback = PlaybackProbe()
    @State private var urlA = ProcessInfo.processInfo.environment["SPIKE_URL_A"] ?? ""
    @State private var urlB = ProcessInfo.processInfo.environment["SPIKE_URL_B"] ?? ""
    @State private var offset = ProcessInfo.processInfo.environment["SPIKE_OFFSET"] ?? "30"

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("PrimeTime · M0 playback probe").font(.title2)
            if playback.running {
                VideoPlayer(player: playback.player)
                Button("Stop") { playback.stop() }
            } else {
                SecureField("Direct-play URL A", text: $urlA)
                SecureField("Direct-play URL B", text: $urlB)
                TextField("Start offset in seconds", text: $offset)
                Button("Play A → B") {
                    Task { await playback.start(urlA: urlA, urlB: urlB, offset: offset) }
                }
            }
            Text(playback.status).font(.headline)
            Text(playback.measurements.joined(separator: "\n"))
                .font(.system(.caption, design: .monospaced))
            Text("Frame timestamps are a decoder proxy. Record visible and audible gaps separately on the Apple TV.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding(50)
        .task {
            // Unattended runs (the tvOS Simulator has no touch input to press Play).
            if ProcessInfo.processInfo.environment["SPIKE_AUTOSTART"] == "1" {
                await playback.start(urlA: urlA, urlB: urlB, offset: offset)
            }
        }
        .onDisappear { playback.stop() }
    }
}
