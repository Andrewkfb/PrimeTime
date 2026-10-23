import Foundation

// Remote-control rules shared by the TV clients. Pure functions, so they're tested with the server.

public enum ChannelNavigation {
    /// The channel up (`direction` > 0, the next higher number) or down from `current`, within
    /// `numbers` and wrapping around. When `current` isn't in the list (it's outside the guide
    /// filter), the nearest number in that direction is used.
    public static func step(from current: Int, direction: Int, in numbers: [Int]) -> Int? {
        let sorted = Array(Set(numbers)).sorted()
        guard !sorted.isEmpty else { return nil }
        if let index = sorted.firstIndex(of: current) {
            let next = (index + (direction > 0 ? 1 : -1) + sorted.count) % sorted.count
            return sorted[next]
        }
        if direction > 0 { return sorted.first { $0 > current } ?? sorted[0] }
        return sorted.last { $0 < current } ?? sorted[sorted.count - 1]
    }
}

/// Channel number entry, from the on-screen keypad or from digit keys. Up to three digits.
public struct ChannelNumberEntry: Sendable, Equatable {
    public static let maxDigits = 3

    public enum Match: Sendable, Equatable {
        case empty
        /// The digits are a channel number.
        case channel(ChannelSummary)
        /// Some channel number starts with the digits.
        case partial
        case none
    }

    public private(set) var digits = ""

    public init() {}

    /// Adds a digit; returns true once all three digits are in, which commits the entry.
    @discardableResult
    public mutating func type(_ digit: Int) -> Bool {
        guard (0...9).contains(digit), digits.count < Self.maxDigits else { return digits.count >= Self.maxDigits }
        digits += String(digit)
        return digits.count >= Self.maxDigits
    }

    public mutating func deleteLast() {
        if !digits.isEmpty { digits.removeLast() }
    }

    public mutating func clear() { digits = "" }

    public var isComplete: Bool { digits.count >= Self.maxDigits }

    /// Leading zeros don't name a channel: "07" isn't 7.
    public var number: Int? {
        guard let value = Int(digits), String(value) == digits else { return nil }
        return value
    }

    public func match(in channels: [ChannelSummary]) -> Match {
        guard !digits.isEmpty else { return .empty }
        if let number, let channel = channels.first(where: { $0.number == number }) { return .channel(channel) }
        return channels.contains { String($0.number).hasPrefix(digits) } ? .partial : .none
    }
}

/// Decides when an airing counts as watched: seen from its start (tuned within its first minute,
/// or Start Over) through to its end. Partial viewing reports nothing.
public struct WatchedTracker: Sendable, Equatable {
    public static let startWindow: TimeInterval = 60

    private var fromStart: Set<Int> = []

    public init() {}

    /// Playback of `airing` began at `position` (a wall-clock time on the channel's schedule).
    public mutating func began(_ airing: Airing, at position: Date) {
        if airing.isCompleteProgram && position.timeIntervalSince(airing.start) <= Self.startWindow { fromStart.insert(airing.id) }
    }

    public mutating func startedOver(_ airing: Airing) { if airing.isCompleteProgram { fromStart.insert(airing.id) } }

    public func isWatchingFromStart(_ airing: Airing) -> Bool { fromStart.contains(airing.id) }

    /// The airing played to its end; returns true when it should be marked watched.
    public mutating func finished(_ airing: Airing) -> Bool { fromStart.remove(airing.id) != nil }

    /// Tuning away (or a playback failure) forgets everything in progress.
    public mutating func reset() { fromStart = [] }
}

/// One channel's airings in start order, for finding what's on at a moment.
public struct ChannelTimeline: Sendable, Equatable {
    public private(set) var airings: [Airing]

    public init(_ airings: [Airing]) {
        self.airings = Self.merged([], airings)
    }

    /// Adds airings from another fetch, replacing ones with the same ID.
    public mutating func merge(_ more: [Airing]) { airings = Self.merged(airings, more) }

    private static func merged(_ a: [Airing], _ b: [Airing]) -> [Airing] {
        var byID: [Int: Airing] = [:]
        for airing in a + b { byID[airing.id] = airing }
        return byID.values.sorted { $0.start < $1.start }
    }

    public func index(at time: Date) -> Int? {
        // Airings are few per channel per day, so a binary search is enough and keeps it O(log n).
        var low = 0, high = airings.count - 1
        while low <= high {
            let mid = (low + high) / 2
            if airings[mid].end <= time { low = mid + 1 } else if airings[mid].start > time { high = mid - 1 } else { return mid }
        }
        return nil
    }

    public func airing(at time: Date) -> Airing? { index(at: time).map { airings[$0] } }

    public func next(after airing: Airing) -> Airing? { airings.first { $0.start >= airing.end } }

    public func previous(before airing: Airing) -> Airing? { airings.last { $0.end <= airing.start } }

    /// The first airing that hasn't ended by `time`.
    public func upcoming(from time: Date) -> Airing? { airings.first { $0.end > time } }
}
