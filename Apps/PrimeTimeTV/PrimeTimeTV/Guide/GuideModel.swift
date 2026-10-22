import Foundation
import Observation
import PrimeTimeCore

/// The guide's rows, focus and airings. Airings load in windows (ten channels by six hours at a time)
/// around the rows on screen and the time window, so a 50+ channel lineup never loads all at once.
@MainActor @Observable
final class GuideModel {
    static let visibleRows = 5
    static let chunkSize = 10
    static let blockLength: TimeInterval = 6 * 3600
    /// Airings are refetched after this long, so playout rebuilds show up.
    static let maxAge: TimeInterval = 300

    var cursor = GuideCursor(now: Date(), windowMinutes: 150)
    /// 0 is Guide, 1 is Library, 2 is Settings.
    var tabFocus = 0
    private(set) var rows: [ChannelSummary] = []
    private(set) var timelines: [Int: ChannelTimeline] = [:]
    private(set) var topRow = 0

    @ObservationIgnored private var api: APIClient?
    @ObservationIgnored private var loaded: Set<String> = []
    @ObservationIgnored private var loading: Set<String> = []
    @ObservationIgnored private var loadedAt = Date.distantPast
    /// Bumped by `invalidate()`, so fetches from before it (or from another server) are dropped.
    @ObservationIgnored private var generation = 0

    func open(api: APIClient, rows: [ChannelSummary], focusChannelID: Int?, windowMinutes: Int) {
        if self.api?.base != api.base { loadedAt = .distantPast }
        self.api = api
        self.rows = rows
        let now = Date()
        cursor = GuideCursor(now: now, row: rows.firstIndex { $0.id == focusChannelID } ?? 0, windowMinutes: windowMinutes)
        cursor.zone = rows.isEmpty ? .filters : .programs
        if now.timeIntervalSince(loadedAt) > Self.maxAge { invalidate() }
        topRow = max(0, min(cursor.row - 2, rows.count - Self.visibleRows))
        ensureLoaded()
    }

    /// New rows (a filter change or a refreshed lineup), keeping the focused channel when it's still there.
    func setRows(_ newRows: [ChannelSummary]) {
        let focused = focusedChannel?.id
        rows = newRows
        cursor.row = newRows.firstIndex { $0.id == focused } ?? 0
        cursor.airingID = nil
        if newRows.isEmpty, cursor.zone != .tabs { cursor.zone = .filters }
        topRow = max(0, min(cursor.row - 2, rows.count - Self.visibleRows))
        ensureLoaded()
    }

    func invalidate() {
        generation += 1
        timelines = [:]
        loaded = []
        loading = []
        loadedAt = Date()
        cursor.catchUp(now: Date())
        ensureLoaded()
    }

    var focusedChannel: ChannelSummary? { rows.indices.contains(cursor.row) ? rows[cursor.row] : nil }

    func airings(for channel: ChannelSummary) -> [Airing] { timelines[channel.id]?.airings ?? [] }

    var focusedAiring: Airing? { focusedChannel.flatMap { cursor.focused(in: airings(for: $0)) } }

    // MARK: Moves

    func moveRow(by delta: Int) -> Bool {
        guard cursor.moveRow(by: delta, rowCount: rows.count) else { return false }
        scrollToFocus()
        return true
    }

    func moveLeft(now: Date) {
        guard let channel = focusedChannel else { return }
        cursor.moveLeft(in: airings(for: channel), now: now)
        ensureLoaded()
    }

    func moveRight() {
        guard let channel = focusedChannel else { return }
        cursor.moveRight(in: airings(for: channel))
        ensureLoaded()
    }

    func focus(channelID: Int) {
        guard let row = rows.firstIndex(where: { $0.id == channelID }) else { return }
        cursor.jump(toRow: row, rowCount: rows.count)
        cursor.zone = .programs
        scrollToFocus()
    }

    func jump(toTop top: Bool) {
        guard !rows.isEmpty else { return }
        cursor.jump(toRow: top ? 0 : rows.count - 1, rowCount: rows.count)
        cursor.zone = cursor.zone == .channels ? .channels : .programs
        scrollToFocus()
    }

    private func scrollToFocus() {
        if cursor.row < topRow { topRow = cursor.row }
        if cursor.row > topRow + Self.visibleRows - 1 { topRow = cursor.row - Self.visibleRows + 1 }
        topRow = max(0, min(topRow, rows.count - Self.visibleRows))
        ensureLoaded()
    }

    // MARK: Loading

    /// Fetches any missing chunk × block around the visible rows and the window (plus three hours ahead,
    /// so moving right never waits on the next program).
    func ensureLoaded() {
        guard let api, !rows.isEmpty else { return }
        let first = max(0, topRow - 2), last = min(rows.count - 1, topRow + Self.visibleRows + 2)
        let from = Self.block(cursor.windowStart), to = cursor.windowEnd.addingTimeInterval(3 * 3600)
        for chunk in (first / Self.chunkSize)...(last / Self.chunkSize) {
            let slice = rows[(chunk * Self.chunkSize)..<min(rows.count, (chunk + 1) * Self.chunkSize)]
            guard let low = slice.map(\.number).min(), let high = slice.map(\.number).max() else { continue }
            var block = from
            while block < to {
                let key = "\(low)-\(high)@\(Int(block.timeIntervalSince1970))"
                let blockStart = block
                block += Self.blockLength
                guard !loaded.contains(key), !loading.contains(key) else { continue }
                loading.insert(key)
                let run = generation
                Task {
                    let guide = try? await api.guide(from: blockStart, to: blockStart.addingTimeInterval(Self.blockLength),
                                                     numbers: low...high)
                    guard run == generation else { return }
                    loading.remove(key)
                    guard let guide else { return }
                    for row in guide.channels {
                        if timelines[row.channel.id] == nil {
                            timelines[row.channel.id] = ChannelTimeline(row.airings)
                        } else {
                            timelines[row.channel.id]?.merge(row.airings)
                        }
                    }
                    loaded.insert(key)
                }
            }
        }
    }

    private static func block(_ date: Date) -> Date {
        let seconds = date.timeIntervalSince1970
        return Date(timeIntervalSince1970: seconds - seconds.truncatingRemainder(dividingBy: blockLength))
    }
}
