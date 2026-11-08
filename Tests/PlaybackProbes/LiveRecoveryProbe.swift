// Compile the real LivePlayer/PlaybackTracks on macOS against a disposable guide adapter.
import AVFoundation
import Foundation
import PrimeTimeCore

@MainActor final class RecoveryFixture {
    let channel = ChannelSummary(id: 1, number: 101, name: "Recovery fixture", logoURL: "", favorite: false, groupIDs: [], orderMode: .custom, entryCount: 1)
    var airings: [Airing] = []
    var available = true
    var requests = 0
    func guide(from: Date, to: Date) -> GuideResponse {
        requests += 1
        var rows = airings
        if !available { for index in rows.indices { rows[index].streamURL = nil } }
        return GuideResponse(from: from, to: to, totalChannels: 1, channels: [.init(channel: channel, airings: rows)])
    }
}

struct APIClient: Sendable {
    let fixture: RecoveryFixture
    func guide(from: Date, to: Date, numbers: ClosedRange<Int>, raw: Bool) async throws -> GuideResponse { await fixture.guide(from: from, to: to) }
    func liveStream(channelID: Int) async throws -> URL { throw URLError(.resourceUnavailable) }
    func now(channelID: Int) async throws -> NowResponse {
        await NowResponse(channel: fixture.channel, current: fixture.airings.first { $0.start <= Date() && Date() < $0.end }, next: nil)
    }
}

@main struct LiveRecoveryProbe {
    @MainActor static func main() async {
        let watchdog = Task.detached {
            try await Task.sleep(for: .seconds(65))
            FileHandle.standardError.write(Data("FAIL: recovery probe exceeded 65 seconds\n".utf8))
            exit(2)
        }
        defer { watchdog.cancel() }
        do { try await run(); print("PASS: bounded availability retry, delayed explicit/implicit gaps, pause and Return to Live (real AVQueuePlayer, macOS)") }
        catch { FileHandle.standardError.write(Data("FAIL: \(error.localizedDescription)\n".utf8)); exit(1) }
    }
    static func check(_ value: Bool, _ message: String) throws {
        if !value { throw NSError(domain: "LiveRecoveryProbe", code: 1, userInfo: [NSLocalizedDescriptionKey: message]) }
    }
    @MainActor static func until(_ message: String, seconds: Double = 15, _ condition: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(seconds)
        while !condition(), Date() < deadline { try await Task.sleep(for: .milliseconds(50)) }
        try check(condition(), message)
    }
    @MainActor static func run() async throws {
        let url = URL(fileURLWithPath: CommandLine.arguments[1]).absoluteString
        let fixture = RecoveryFixture()
        let live = LivePlayer()
        defer { live.stop() }
        var problems = 0
        live.onProblem = { _, _ in problems += 1 }
        let now = Date()
        fixture.airings = [Airing(id: 1, channelID: 1, start: now, end: now.addingTimeInterval(30), itemID: 1, kind: "movie", title: "Credential fixture", streamURL: url)]
        fixture.available = false
        FileHandle.standardError.write(Data("Checking missing credential recovery\n".utf8))
        live.tune(fixture.channel, api: APIClient(fixture: fixture))
        try await until("Missing credential did not show its availability state") { live.status == .playbackUnavailable }
        fixture.available = true
        try await until("Restoring credentials did not retry within 15 seconds") { live.status == .playing }
        try check(fixture.requests >= 2 && problems == 0, "Availability failure incorrectly flagged a media file")
        live.stop()
        FileHandle.standardError.write(Data("Credential recovery passed\n".utf8))

        for explicitGap in [true, false] {
            FileHandle.standardError.write(Data("Checking delayed gap (explicit=\(explicitGap))\n".utf8))
            let start = Date().addingTimeInterval(-4)
            var first = Airing(id: 10, channelID: 1, start: start, end: start.addingTimeInterval(8), itemID: 1, kind: "movie", title: "Before gap", streamURL: url)
            first.outPoint = 8
            var rows = [first]
            if explicitGap { rows.append(Airing(id: 11, channelID: 1, start: first.end, end: first.end.addingTimeInterval(2), itemID: 0, kind: "offAir", title: "Gap", airingKind: "offAir")) }
            rows.append(Airing(id: 12, channelID: 1, start: first.end.addingTimeInterval(2), end: first.end.addingTimeInterval(32), itemID: 1, kind: "movie", title: "After gap", streamURL: url))
            fixture.airings = rows
            live.tune(fixture.channel, api: APIClient(fixture: fixture))
            try await until("Could not tune gap fixture") { live.status == .playing }
            live.startOver()
            try await until("Delayed viewer skipped the gap", seconds: 12) { if case .offAir = live.status { return true }; return false }
            try check(live.behind > 3, "Gap jumped to live")
            live.togglePause()
            let frozen = live.position
            try await Task.sleep(for: .seconds(3))
            try check(live.isPaused && live.position == frozen, "Gap advanced while paused")
            live.togglePause()
            try await until("Gap did not continue at its next program", seconds: 5) { live.current?.id == 12 && live.status == .playing }
            try check(live.behind > 3, "Gap continuation discarded the delay")
            live.returnToLive()
            try await until("Return to Live failed") { live.status == .playing && live.behind <= 3 }
            live.stop()
        }
    }
}
