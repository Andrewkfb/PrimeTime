import Foundation
import PrimeTimeCore

struct ChannelProgramming: Codable, Sendable, Equatable {
    enum Mode: String, Codable, Sendable { case simple, programmed }
    var mode: Mode = .simple
    var randomStart = false
    var keepPartsTogether = true
    var shuffleSlots = false
    var templates: [DayTemplate] = []
    var overrides: [DatedOverride] = []
    var filler = FillerSettings()

    init() {}
    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(Mode.self, forKey: .mode) ?? .simple
        randomStart = try c.decodeIfPresent(Bool.self, forKey: .randomStart) ?? false
        keepPartsTogether = try c.decodeIfPresent(Bool.self, forKey: .keepPartsTogether) ?? true
        shuffleSlots = try c.decodeIfPresent(Bool.self, forKey: .shuffleSlots) ?? false
        templates = try c.decodeIfPresent([DayTemplate].self, forKey: .templates) ?? []
        overrides = try c.decodeIfPresent([DatedOverride].self, forKey: .overrides) ?? []
        filler = try c.decodeIfPresent(FillerSettings.self, forKey: .filler) ?? FillerSettings()
    }

    mutating func validate(entries: [ChannelEntry], simpleOrder: OrderMode) throws {
        if mode == .programmed, templates.isEmpty {
            var slot = ProgramSlot()
            slot.id = "default"
            slot.startMinute = 360
            slot.order = simpleOrder == .random ? .shuffle : simpleOrder == .releaseDate ? .inOrder
                : simpleOrder == .custom ? .custom : simpleOrder == .show ? .show
                : simpleOrder == .season ? .season : simpleOrder == .miniMarathon ? .miniMarathon : .seasonEpisode
            templates = [DayTemplate(id: "default", slots: [slot])]
        }
        func check(_ condition: Bool, _ message: String) throws {
            if !condition { throw ChannelValidationError(description: message) }
        }
        try check(templates.count <= 8, "A channel can have up to 8 day templates.")
        try check(Set(templates.map(\.id)).count == templates.count, "Day templates need unique IDs.")
        try check(!templates.contains { $0.id.hasPrefix("@date/") }, "Day template IDs cannot start with @date/.")
        try check(overrides.count <= 366, "A channel can keep up to 366 dated overrides. Remove expired dates to add more.")
        try check(overrides.allSatisfy { Self.validDate($0.date) }, "Override dates use a valid YYYY-MM-DD date.")
        try check(Set(overrides.map(\.date)).count == overrides.count, "A channel can have only one override per date.")
        for template in allTemplates {
            try check(!template.id.isEmpty && template.id.count <= 80 && !template.name.trimmingCharacters(in: .whitespaces).isEmpty && template.name.count <= 80,
                      "Give each day template a name of up to 80 characters.")
            try check(template.days.allSatisfy { (1...7).contains($0) } && (template.match != .chosen || !template.days.isEmpty), "Choose at least one valid day.")
            try check(Self.validMonthDay(template.dateStart) && Self.validMonthDay(template.dateEnd), "Yearly dates use MM-DD, such as 12-01.")
            try check((1...100).contains(template.slots.count), "Each day template needs 1–100 slots.")
            try check(Set(template.slots.map(\.id)).count == template.slots.count, "Slots need unique IDs within their template.")
            for slot in template.slots {
                try check(!slot.id.isEmpty && slot.id.count <= 80, "Each slot needs an ID.")
                try check(slot.startMinute == nil || (0...1439).contains(slot.startMinute!), "Set a slot time between midnight and 11:59 PM.")
                try check((1...50).contains(slot.count) && (15...720).contains(slot.minutes) && (0...10).contains(slot.discardAttempts), "Slot counts are 1–50, durations 15–720 minutes, and fit attempts 0–10.")
                try check(slot.title.count <= 120 && (slot.guide != .block || !slot.title.trimmingCharacters(in: .whitespaces).isEmpty), "A guide block needs a title of up to 120 characters.")
                if let entry = slot.entry {
                    try check(entries.contains(entry), "A slot source must also be in the channel's content.")
                    if slot.season != nil { try check(entry.kind == .series && slot.season! >= 0, "A season source needs a show and a nonnegative season number.") }
                } else { try check(slot.season == nil, "Choose a show before choosing a season.") }
                try check(slot.filler != .folder || !(slot.fillerFolder ?? "").isEmpty, "Choose the slot's filler folder.")
            }
        }
        try check((1...20).contains(filler.clips) && (1...15).contains(filler.minutes), "Filler breaks allow 1–20 clips or 1–15 minutes.")
        try check(filler.fallbackItemID == nil || filler.fallbackItemID! > 0, "Choose a valid fallback clip.")
    }

    /// Override keys isolate sequence/rotation cursors from recurring templates, even when copied.
    var allTemplates: [DayTemplate] { templates + overrides.map(\.dayTemplate) }

    func template(on date: Date, calendar: Calendar) -> DayTemplate? {
        if let override = overrides.first(where: { $0.date == Self.dateKey(date, calendar: calendar) }) { return override.dayTemplate }
        return templates.first { $0.matches(date, calendar: calendar) }
    }

    static func dateKey(_ date: Date, calendar: Calendar) -> String {
        let c = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year!, c.month!, c.day!)
    }

    static func validDate(_ value: String) -> Bool {
        let parts = value.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3, (1...9999).contains(parts[0]), (1...12).contains(parts[1]), (1...31).contains(parts[2]),
              value == String(format: "%04d-%02d-%02d", parts[0], parts[1], parts[2]) else { return false }
        var cal = Calendar(identifier: .gregorian); cal.timeZone = TimeZone(secondsFromGMT: 0)!
        guard let date = cal.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])) else { return false }
        return dateKey(date, calendar: cal) == value
    }

    static func validMonthDay(_ value: String) -> Bool {
        let parts = value.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 2, value == String(format: "%02d-%02d", parts[0], parts[1]), (1...12).contains(parts[0]), (1...31).contains(parts[1]) else { return false }
        let cal = Calendar(identifier: .gregorian)
        guard let date = cal.date(from: DateComponents(year: 2000, month: parts[0], day: parts[1])) else { return false }
        return cal.component(.month, from: date) == parts[0] && cal.component(.day, from: date) == parts[1]
    }
}

struct DatedOverride: Codable, Sendable, Equatable {
    var date: String
    var template: DayTemplate

    var dayTemplate: DayTemplate {
        var result = template
        result.id = "@date/" + date
        // Recurrence conditions on the copied template have no meaning for a dated override.
        result.match = .everyDay; result.days = []
        return result
    }
}

struct DayTemplate: Codable, Sendable, Equatable {
    enum Match: String, Codable, Sendable { case everyDay, weekdays, weekends, chosen, yearly }
    var id = UUID().uuidString
    var name = "Every day"
    var match: Match = .everyDay
    /// Calendar weekday: Sunday = 1.
    var days: [Int] = []
    var dateStart = "12-01"
    var dateEnd = "12-24"
    var slots: [ProgramSlot] = []

    func matches(_ date: Date, calendar: Calendar) -> Bool {
        let weekday = calendar.component(.weekday, from: date)
        switch match {
        case .everyDay: return true
        case .weekdays: return (2...6).contains(weekday)
        case .weekends: return weekday == 1 || weekday == 7
        case .chosen: return days.contains(weekday)
        case .yearly:
            let key = String(format: "%02d-%02d", calendar.component(.month, from: date), calendar.component(.day, from: date))
            return dateStart <= dateEnd ? key >= dateStart && key <= dateEnd : key >= dateStart || key <= dateEnd
        }
    }
}

struct ProgramSlot: Codable, Sendable, Equatable {
    enum Order: String, Codable, Sendable { case inOrder, seasonEpisode, shuffle, random, shuffleShows, custom, show, season, miniMarathon }
    enum Amount: String, Codable, Sendable { case one, episodeParts, count, all, duration, untilNext }
    enum Tail: String, Codable, Sendable { case next, filler, offAir }
    enum Rotation: String, Codable, Sendable { case mix, ordered, shuffled }
    enum Guide: String, Codable, Sendable { case each, block, hidden }
    enum Filler: String, Codable, Sendable { case channel, folder, none }
    var id = UUID().uuidString
    /// nil means all channel content. A copied entry is stable when the content list is reordered.
    var entry: ChannelEntry?
    var season: Int?
    var order: Order = .custom
    /// nil means right after the previous slot; otherwise local minutes since midnight.
    var startMinute: Int?
    var skipIfLate = false
    var amount: Amount = .untilNext
    var count = 1
    var minutes = 60
    var tail: Tail = .next
    var trim = false
    var discardAttempts = 0
    var rotation: Rotation = .mix
    var guide: Guide = .each
    var title = ""
    var filler: Filler = .channel
    var fillerFolder: String?
}

struct FillerSettings: Codable, Sendable, Equatable {
    enum Amount: String, Codable, Sendable { case clips, minutes }
    enum Placement: String, Codable, Sendable { case before, after, both }
    enum Order: String, Codable, Sendable { case ordered, shuffle }
    enum Padding: String, Codable, Sendable { case off, halfHour, hour, quarterHour }
    var folder: String?
    var amount: Amount = .clips
    var clips = 1
    var minutes = 2
    var placement: Placement = .after
    var order: Order = .shuffle
    var padding: Padding = .off
    var trim = true
    /// nil means the off-air slate. Otherwise this one video repeats to fill the gap.
    var fallbackItemID: Int?
}
