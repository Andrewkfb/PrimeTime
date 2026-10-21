import Foundation

/// Focus and paging in the TV guide grid. The grid shows a window of `windowMinutes` from a half hour
/// that's never before the current one (no past programs). Left and right move between programs and
/// page the window in half hours; up and down keep the focus time, like a cable guide, so a long movie
/// doesn't send you back to its start on every row.
public struct GuideCursor: Sendable, Equatable {
    public enum Zone: Sendable, Equatable {
        case tabs
        case filters
        /// The channel column on the left of the grid.
        case channels
        case programs
    }

    public static let slot: TimeInterval = 1800

    public var zone: Zone = .programs
    public var row = 0
    /// The focused program, once the row's airings are known.
    public var airingID: Int?
    /// The time up and down aim for (the start of the last program reached with left or right).
    public var focusTime: Date
    public var windowStart: Date
    public var windowMinutes: Int

    public init(now: Date, row: Int = 0, windowMinutes: Int) {
        self.row = row
        self.focusTime = now
        self.windowStart = Self.halfHour(before: now)
        self.windowMinutes = windowMinutes
    }

    public var windowEnd: Date { windowStart.addingTimeInterval(TimeInterval(windowMinutes) * 60) }

    public static func halfHour(before date: Date) -> Date {
        let seconds = date.timeIntervalSince1970
        return Date(timeIntervalSince1970: seconds - seconds.truncatingRemainder(dividingBy: slot))
    }

    /// The time a row change or a newly loaded row aims for.
    public var anchor: Date { max(focusTime, windowStart) }

    /// The focused airing in a row's airings, resolving it from the anchor when the row just changed.
    public func focused(in airings: [Airing]) -> Airing? {
        if let airingID, let airing = airings.first(where: { $0.id == airingID }) { return airing }
        return ChannelTimeline(airings).airing(at: anchor) ?? ChannelTimeline(airings).upcoming(from: anchor)
    }

    /// Keeps the window from falling behind the clock (called when the guide refreshes).
    public mutating func catchUp(now: Date) {
        let base = Self.halfHour(before: now)
        if windowStart < base { windowStart = base }
        if focusTime < now { focusTime = now }
    }

    // MARK: Moves

    /// Up or down within the grid; returns false at the top of the list, where focus leaves for the filters.
    public mutating func moveRow(by delta: Int, rowCount: Int) -> Bool {
        let target = row + delta
        guard target >= 0 else { return false }
        guard rowCount > 0 else { return true }
        row = min(target, rowCount - 1)
        airingID = nil
        return true
    }

    public mutating func jump(toRow target: Int, rowCount: Int) {
        row = max(0, min(target, rowCount - 1))
        airingID = nil
        zone = zone == .channels ? .channels : .programs
    }

    /// Left: the previous program, paging the window back no further than now; from the first
    /// current program, the channel column.
    public mutating func moveLeft(in airings: [Airing], now: Date) {
        guard zone == .programs else { return }
        guard let current = focused(in: airings), let previous = ChannelTimeline(airings).previous(before: current),
              previous.end > now else {
            zone = .channels
            return
        }
        let base = Self.halfHour(before: now)
        airingID = previous.id
        focusTime = max(previous.start, base)
        if previous.start < windowStart { windowStart = max(base, Self.halfHour(before: previous.start)) }
    }

    /// Right: from the channel column into the grid, or the next program, paging the window forward a
    /// half hour at a time until the program starts in view. Stops at `horizon` (the end of the playout).
    public mutating func moveRight(in airings: [Airing], horizon: Date? = nil) {
        if zone == .channels {
            zone = .programs
            airingID = nil
            return
        }
        guard zone == .programs, let current = focused(in: airings),
              let next = ChannelTimeline(airings).next(after: current) else { return }
        if let horizon, next.start >= horizon { return }
        airingID = next.id
        focusTime = next.start
        let lastSlot = TimeInterval(windowMinutes) * 60 - Self.slot
        while next.start >= windowStart.addingTimeInterval(lastSlot) { windowStart += Self.slot }
    }

    // MARK: Layout

    public struct Cell: Sendable, Equatable {
        public var airing: Airing
        /// Offset and width as fractions of the window.
        public var x: Double
        public var width: Double
        /// The program started before the window.
        public var continues: Bool
        public var isOnNow: Bool
        /// How much of an on-now program has played, 0...1.
        public var progress: Double
    }

    /// The row's programs that overlap the window, positioned as fractions of its width.
    public func cells(for airings: [Airing], now: Date) -> [Cell] {
        let start = windowStart, end = windowEnd, length = end.timeIntervalSince(start)
        return airings.filter { $0.end > start && $0.start < end }.map { airing in
            let from = max(airing.start, start), to = min(airing.end, end)
            let onNow = airing.start <= now && airing.end > now
            let total = airing.end.timeIntervalSince(airing.start)
            return Cell(airing: airing, x: from.timeIntervalSince(start) / length, width: to.timeIntervalSince(from) / length,
                        continues: airing.start < start, isOnNow: onNow,
                        progress: onNow && total > 0 ? now.timeIntervalSince(airing.start) / total : 0)
        }
    }

    /// Ruler marks every half hour across the window.
    public var rulerMarks: [Date] {
        stride(from: 0, to: windowMinutes, by: 30).map { windowStart.addingTimeInterval(TimeInterval($0) * 60) }
    }
}
