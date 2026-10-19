import AVFoundation
import QuartzCore
import SwiftUI

@MainActor
final class PlaybackProbe: ObservableObject {
    let player = AVQueuePlayer()
    @Published private(set) var running = false
    @Published private(set) var status = "Enter two direct-play MP4 URLs. Credentials are not saved."
    @Published private(set) var measurements: [String] = []
    private var poll: Task<Void, Never>?
    private var generation = UUID()

    func stop() {
        generation = UUID()
        poll?.cancel()
        poll = nil
        player.pause()
        player.removeAllItems()
        running = false
    }

    func start(urlA: String, urlB: String, offset: String) async {
        stop()
        measurements = []
        guard let a = mediaURL(urlA), let b = mediaURL(urlB),
              let seconds = Double(offset), seconds.isFinite, seconds >= 0 else {
            status = "Enter HTTP(S) URLs and a nonnegative offset."
            return
        }
        let run = generation
        running = true
        status = "Loading A and seeking…"
        let itemA = AVPlayerItem(url: a)
        let itemB = AVPlayerItem(url: b)
        let outputA = AVPlayerItemVideoOutput(pixelBufferAttributes: nil)
        let outputB = AVPlayerItemVideoOutput(pixelBufferAttributes: nil)
        itemA.add(outputA)
        itemB.add(outputB)
        player.insert(itemA, after: nil)
        player.insert(itemB, after: itemA)
        player.automaticallyWaitsToMinimizeStalling = true
        player.actionAtItemEnd = .advance
        let requested = CACurrentMediaTime()
        do {
            let duration = try await itemA.asset.load(.duration).seconds
            guard run == generation else { return }
            guard duration.isFinite, seconds < duration else {
                stop()
                status = "Offset must be before the end of A."
                return
            }
            let seekRequested = CACurrentMediaTime()
            let sought = await player.seek(to: CMTime(seconds: seconds, preferredTimescale: 600),
                                           toleranceBefore: .zero, toleranceAfter: .zero)
            guard run == generation else { return }
            guard sought else {
                stop()
                status = "The seek was interrupted."
                return
            }
            record("Seek call → completion", CACurrentMediaTime() - seekRequested)
            status = "Playing A; B is queued"
            player.play()
            poll = Task { [weak self] in
                var firstA: Double?
                var lastA: Double?
                var firstB: Double?
                while !Task.isCancelled {
                    guard let self, self.generation == run else { return }
                    let now = CACurrentMediaTime()
                    if itemA.status == .failed || itemB.status == .failed {
                        self.stop()
                        self.status = "Playback failed. Check direct-play support, credentials and network access."
                        return
                    }
                    if self.player.currentItem === itemA,
                       Self.consumeFrame(outputA, hostTime: now) {
                        lastA = now
                        if firstA == nil {
                            firstA = now
                            self.record("Request → first decoded A frame", now - requested)
                            self.record("Seek call → first decoded A frame", now - seekRequested)
                        }
                    }
                    if firstB == nil, self.player.currentItem === itemB,
                       Self.consumeFrame(outputB, hostTime: now) {
                        firstB = now
                        self.status = "Playing B"
                        if let lastA {
                            self.record("Last A → first B decoded frame (proxy)", now - lastA)
                        } else {
                            self.measurements.append("No A frame sampled; handoff measurement invalid.")
                        }
                    }
                    if self.player.currentItem == nil {
                        self.stop()
                        self.status = firstB == nil ? "Finished without a B frame sample." : "Finished. Record the visible/audio result."
                        return
                    }
                    // Sampling resolution is ~16 ms plus scheduling jitter; not a display latency measurement.
                    try? await Task.sleep(for: .milliseconds(16))
                }
            }
        } catch {
            guard run == generation else { return }
            stop()
            status = "Could not load A. Check its URL, credentials and MP4 compatibility."
        }
    }

    private func mediaURL(_ text: String) -> URL? {
        guard let url = URL(string: text), let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme), url.host != nil else { return nil }
        return url
    }

    private static func consumeFrame(_ output: AVPlayerItemVideoOutput, hostTime: Double) -> Bool {
        let time = output.itemTime(forHostTime: hostTime)
        guard output.hasNewPixelBuffer(forItemTime: time) else { return false }
        return output.copyPixelBuffer(forItemTime: time, itemTimeForDisplay: nil) != nil
    }

    private func record(_ label: String, _ seconds: Double) {
        let line = "\(label): \(Int(seconds * 1000)) ms"
        measurements.append(line)
        print(line)
    }
}
