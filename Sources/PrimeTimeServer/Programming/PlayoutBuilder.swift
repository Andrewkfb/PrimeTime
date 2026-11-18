import Foundation
import PrimeTimeCore

/// An airing before it's stored. Times are Unix seconds (UTC).
struct AiringDraft: Sendable, Equatable {
    var start: Int
    var end: Int
    var itemID: Int
    /// Position in the sequence it came from, so a rebuild can continue after it.
    var seqIndex: Int
    /// The local day whose shuffle it came from (Random only).
    var seqDay: String?
    var airingKind = "program"
    var inPoint = 0.0
    var outPoint: Double?
    var guideGroup: String?
    var guideTitle: String?
    var guideHidden = false
    var loop = false
    var cursor: String?
    // Preview-only provenance. Not persisted or included in TV/guide payloads.
    var sourceTemplateID: String?
    var sourceSlotID: String?
    var preservedInPreview = false

    // Equality is the persisted playout contract; admin-only annotations aren't scheduling state.
    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.start == rhs.start && lhs.end == rhs.end && lhs.itemID == rhs.itemID
            && lhs.seqIndex == rhs.seqIndex && lhs.seqDay == rhs.seqDay && lhs.airingKind == rhs.airingKind
            && lhs.inPoint == rhs.inPoint && lhs.outPoint == rhs.outPoint && lhs.guideGroup == rhs.guideGroup
            && lhs.guideTitle == rhs.guideTitle && lhs.guideHidden == rhs.guideHidden
            && lhs.loop == rhs.loop && lhs.cursor == rhs.cursor
    }
}

/// Lays programs back to back. Sequential modes cycle through one list; Random takes a fresh
/// seeded shuffle at the start of each local day. Deterministic for the same inputs.
struct PlayoutBuilder {
    var channelID: Int
    var mode: OrderMode
    /// Already ordered for the mode (natural order for Random).
    var programs: [ProgramCandidate]
    var calendar: Calendar
    var keepPartsTogether = true
    var randomStart = false

    static let horizon = 7 * 86_400

    func day(of time: Int) -> String { scheduleDay(time, calendar: calendar) }

    func sequence(day: String?) -> [ProgramCandidate] {
        guard mode == .random, let day else { return ProgramList.playUnits(programs, keepParts: keepPartsTogether).flatMap { $0 } }
        // Shuffle units, so a collection followed in its own order moves as one block. Without blocks every
        // unit is one program and the shuffle is the same as shuffling the programs.
        return seededShuffle(ProgramList.playUnits(programs, keepParts: keepPartsTogether), seed: dailySeed(channelID: channelID, day: day)).flatMap { $0 }
    }

    /// Builds from `start` until an airing ends at or after `until`, continuing after `resume`
    /// (the last airing kept) when given.
    func build(from start: Int, until: Int, resume: AiringDraft?) -> [AiringDraft] {
        guard !programs.isEmpty, start < until else { return [] }
        var time = start
        var currentDay = mode == .random ? day(of: time) : nil
        var list = sequence(day: currentDay)
        var index = 0
        if randomStart, resume == nil {
            let units = ProgramList.playUnits(list, keepParts: keepPartsTogether)
            var rng = SplitMix64(seed: dailySeed(channelID: channelID, day: day(of: start)) ^ UInt64(max(0, start)))
            index = units.prefix(rng.next(below: units.count)).reduce(0) { $0 + $1.count }
        } else if let resume {
            if mode != .random || resume.seqDay == currentDay {
                // Continue after the same item if it's still in the list; otherwise after the same position.
                if let position = list.firstIndex(where: { $0.itemID == resume.itemID }) {
                    index = position + 1
                } else {
                    index = resume.seqIndex + 1
                }
            }
        }
        var result: [AiringDraft] = []
        while time < until {
            if mode == .random {
                let today = day(of: time)
                if today != currentDay {
                    currentDay = today
                    list = sequence(day: today)
                    index = 0
                }
            }
            let position = index % list.count
            let program = list[position]
            result.append(AiringDraft(start: time, end: time + program.duration, itemID: program.itemID,
                                      seqIndex: position, seqDay: currentDay))
            time += program.duration
            index = position + 1
        }
        return result
    }

    /// New channels start at the current half hour, so the guide reads naturally.
    static func halfHour(before time: Int) -> Int { time - time % 1800 }
}
