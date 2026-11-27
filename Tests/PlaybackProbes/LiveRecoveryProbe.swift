// Compile the real LivePlayer/PlaybackTracks on macOS against a disposable guide adapter.
import AVFoundation
import Foundation
import PrimeTimeCore

@MainActor final class RecoveryFixture {
    let channel = ChannelSummary(id: 1, number: 101, name: "Recovery fixture", logoURL: "", favorite: false, groupIDs: [], orderMode: .custom, entryCount: 1)
    var airings: [Airing] = []
    var available = true
    var requests = 0
    var demand: OnDemandDetail?
    var demandLookups = 0
    var delayDemand = false
    var demandReports: [OnDemandPlaybackEvent] = []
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
    @MainActor func onDemandDetail(_ item: OnDemandItem) async throws -> OnDemandDetail {
        fixture.demandLookups += 1
        if fixture.delayDemand { try await Task.sleep(for: .milliseconds(300)) }
        guard let detail = fixture.demand, detail.item.id == item.id else { throw URLError(.fileDoesNotExist) }
        return detail
    }
    func onDemandHome() async throws -> OnDemandHome { OnDemandHome(shelves: []) }
    func onDemandFavorite(container: OnDemandItem, favorite: Bool) async throws -> OnDemandItem { throw URLError(.unsupportedURL) }
    func onDemandFavorite(itemID: Int, favorite: Bool) async throws -> OnDemandItem { throw URLError(.unsupportedURL) }
    func setNumberedCourse(groupID: Int, numbered: Bool) async throws { throw URLError(.unsupportedURL) }
    @MainActor func onDemandPlayback(itemID: Int, event: OnDemandPlaybackEvent) async throws { fixture.demandReports.append(event) }
}

@main struct LiveRecoveryProbe {
    @MainActor static func main() async {
        let watchdog = Task.detached {
            try await Task.sleep(for: .seconds(65))
            FileHandle.standardError.write(Data("FAIL: recovery probe exceeded 65 seconds\n".utf8))
            exit(2)
        }
        defer { watchdog.cancel() }
        do {
            try await checkSleepTimer()
            try await run()
            print("PASS: live recovery, delayed gaps, and sleep at live and on-demand program ends (real AVFoundation players, macOS)")
        }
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

    @MainActor static func checkSleepTimer() async throws {
        let url = URL(fileURLWithPath: CommandLine.arguments[1]).absoluteString
        let fixture = RecoveryFixture()
        let live = LivePlayer()
        FileHandle.standardError.write(Data("Checking sleep at the end of a delayed program\n".utf8))
        let start = Date().addingTimeInterval(-2)
        let current = Airing(id: 20, channelID: 1, start: start, end: start.addingTimeInterval(5), itemID: 1,
                             kind: "movie", title: "Trimmed program", streamURL: url, outPoint: 5)
        let next = Airing(id: 21, channelID: 1, start: current.end, end: current.end.addingTimeInterval(30), itemID: 1,
                          kind: "movie", title: "Program after sleep", streamURL: url)
        fixture.airings = [current, next]
        var programAtSleep: Int?
        var nextStarted = false
        live.onAiringChanged = { if $0.id == next.id { nextStarted = true } }
        live.onProgramEnded = { [weak live] in
            programAtSleep = live?.current?.id
            live?.stop()
        }
        live.stopsAfterProgram = true
        live.tune(fixture.channel, api: APIClient(fixture: fixture))
        try await until("Could not tune sleep timer fixture") { live.status == .playing && live.player.items().count == 2 }
        live.startOver()
        live.togglePause()
        try await Task.sleep(for: .seconds(4))
        try check(programAtSleep == nil && live.isPaused && live.current?.id == current.id,
                  "Sleep timer used the scheduled wall-clock end while playback was paused")
        live.togglePause()
        try await until("Sleep timer did not fire at the delayed trim boundary", seconds: 10) { programAtSleep != nil }
        try check(programAtSleep == current.id && !nextStarted && live.player.items().isEmpty,
                  "A queued successor started before sleep")

        FileHandle.standardError.write(Data("Checking sleep during on-demand loading and at program end\n".utf8))
        let demand = OnDemandModel()
        let first = OnDemandItem(id: 1, kind: "video", title: "First video", runtimeTicks: 300_000_000, positionTicks: 280_000_000)
        let second = OnDemandItem(id: 2, kind: "video", title: "Next video")
        fixture.demand = OnDemandDetail(item: first, overview: nil, streamURL: url, children: [], similar: [], channels: [],
                                        nextItemID: nil, numberedCourse: false, autoPlay: .next, siblings: [first, second])
        await demand.load(api: APIClient(fixture: fixture))
        fixture.delayDemand = true
        let pending = Task { await demand.start(first, settings: AppleTVSettings()) }
        try await until("On-demand lookup did not start") { fixture.demandLookups == 1 }
        demand.stop()
        let startedAfterStop = await pending.value
        try check(!startedAfterStop && demand.player.currentItem == nil && fixture.demandReports.isEmpty,
                  "A pending lookup started playback after sleep")

        fixture.delayDemand = false
        var demandEnded = false
        demand.onProgramEnded = { [weak demand] in
            demandEnded = true
            demand?.stop()
            return true
        }
        let started = await demand.start(first, settings: AppleTVSettings())
        try check(started && demand.upNext?.id == second.id, "On-demand sleep fixture had no Auto Play successor")
        try await until("On-demand sleep did not report completion") { demandEnded && fixture.demandReports.count == 2 }
        try check(fixture.demandReports.map(\.kind) == [.started, .stopped] && fixture.demandReports.last?.ended == true &&
                  demand.player.currentItem == nil && demand.upNext == nil && fixture.demandLookups == 3,
                  "On-demand sleep lost its completed report or tried to start the next item")
        FileHandle.standardError.write(Data("Live and on-demand sleep checks passed\n".utf8))
    }
}
