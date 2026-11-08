import Foundation

/// Schedule decisions shared by TV players, independent of media frameworks and the device clock.
public enum LivePlaybackRules {
    public static let liveTolerance: TimeInterval = 3

    /// Queue exhaustion must advance a delayed viewer through the schedule, including gaps.
    public static func boundaryTarget(after airing: Airing, position: Date?, paused: Bool, now: Date) -> Date? {
        paused || position.map { now.timeIntervalSince($0) > liveTolerance } == true ? min(airing.end, now) : nil
    }

    public static let availabilityRetrySeconds: TimeInterval = 10

    public struct SeekTarget: Sendable, Equatable {
        public var date: Date
        public var isLive: Bool
    }

    /// Rewinding stops at the fetched schedule; seeking close to live snaps to the current clock.
    public static func seekTarget(requested: Date, earliest: Date, now: Date) -> SeekTarget {
        let clamped = min(max(requested, earliest), now)
        let live = clamped >= now.addingTimeInterval(-liveTolerance)
        return SeekTarget(date: live ? now : clamped, isLive: live)
    }

    /// A load can cross an airing boundary. The caller must select again rather than seek an expired file.
    public static func tuneInOffset(for airing: Airing, at date: Date) -> Double? {
        guard date >= airing.start, date < airing.end,
              airing.airingKind != "live", airing.airingKind != "offAir" else { return nil }
        return airing.mediaOffset(at: date)
    }

    public static func position(for airing: Airing, mediaSeconds: Double) -> Date? {
        guard mediaSeconds.isFinite else { return nil }
        return airing.start.addingTimeInterval(mediaSeconds - (airing.inPoint ?? 0))
    }

    public enum EndAction: Sendable, Equatable {
        case repeatFrom(Double)
        case advance
    }

    /// Media-file completion repeats a fallback until its scheduled end, including a final partial loop.
    public static func endAction(for airing: Airing, at position: Date) -> EndAction {
        if airing.loop == true, position < airing.end { return .repeatFrom(airing.inPoint ?? 0) }
        return .advance
    }

    public enum QueueAction: Sendable, Equatable {
        case append(Airing)
        case extendTimeline
        case wait
    }

    /// Keep one successor prepared. Gaps, off-air slates and live URLs need a fresh tune at the boundary.
    public static func queueAction(timeline: ChannelTimeline, after airing: Airing,
                                   queuedCount: Int, preparingNext: Bool) -> QueueAction {
        guard !preparingNext, queuedCount > 0, queuedCount < 2,
              airing.airingKind != "live", airing.airingKind != "offAir" else { return .wait }
        guard let next = timeline.next(after: airing) else { return .extendTimeline }
        guard next.start == airing.end, next.airingKind != "offAir", next.airingKind != "live",
              let url = next.streamURL, !url.isEmpty else { return .wait }
        return .append(next)
    }
}

/// A looping fallback's schedule position advances across media wraps and freezes while paused.
public struct LoopPlaybackClock: Sendable, Equatable {
    private var anchorPosition: Date
    private var anchorClock: Date
    public private(set) var isPaused = false

    public init(position: Date, now: Date) {
        anchorPosition = position
        anchorClock = now
    }

    public func position(at now: Date) -> Date {
        isPaused ? anchorPosition : anchorPosition.addingTimeInterval(max(0, now.timeIntervalSince(anchorClock)))
    }

    public mutating func pause(at now: Date) {
        anchorPosition = position(at: now)
        anchorClock = now
        isPaused = true
    }

    public mutating func resume(at now: Date) {
        guard isPaused else { return }
        anchorClock = now
        isPaused = false
    }
}
