import Foundation
import PrimeTimeCore

/// Owns the `airings` table. Saving changed programming rebuilds after the current airing and its break; a sync
/// or the nightly job rebuilds only channels whose program list changed and extends the rest.
actor PlayoutService {
    let db: Database
    let now: @Sendable () -> Date
    let calendar: Calendar
    /// Airings that ended longer ago than this are pruned (live rewind only reaches into today).
    static let retention = 36 * 3600

    init(db: Database, calendar: Calendar = .current, now: @escaping @Sendable () -> Date = { Date() }) {
        self.db = db
        self.calendar = calendar
        self.now = now
    }

    private var nowSeconds: Int { Int(now().timeIntervalSince1970) }

    func builder(channelID: Int, mode: OrderMode, entries: [ChannelEntry], follow: Bool = true,
                 context: ExpansionContext? = nil) throws -> PlayoutBuilder {
        let ordered = ProgramList.order(try ProgramList.expand(entries, db: db, followCollectionOrder: follow, context: context), mode: mode)
        return PlayoutBuilder(channelID: channelID, mode: mode, programs: ordered, calendar: calendar)
    }

    private func channelEngine(_ id: Int, context: ExpansionContext? = nil) throws -> ScheduleEngine? {
        guard let draft = try ChannelStore(db: db).draft(id: id) else { return nil }
        return try ScheduleEngine.load(channelID: id, draft: draft, db: db, calendar: calendar, context: context)
    }

    static func hash(_ builder: PlayoutBuilder) -> String {
        let text = builder.mode.rawValue + ":" + builder.programs.map { "\($0.itemID)/\($0.duration)\($0.block.map { "/" + $0 } ?? "")" }
            .joined(separator: ",")
        return String(stableHash(text), radix: 16)
    }

    func today() -> String {
        PlayoutBuilder(channelID: 0, mode: .custom, programs: [], calendar: calendar).day(of: nowSeconds)
    }

    // MARK: Rebuilding

    func saveChannel(id: Int, draft: ChannelDraft, updatedAt: String) throws {
        let store = ChannelStore(db: db)
        try db.transaction {
            let previousOverrides = try store.draft(id: id)?.programming.overrides
            let saved = try store.update(id: id, draft, now: updatedAt)
            let engine = try ScheduleEngine.load(channelID: id, draft: saved, db: db, calendar: calendar)
            guard !engine.needsRepair else { return }
            let fingerprint = engine.fingerprint
            guard try storedFingerprint(channelID: id) != fingerprint else { return }
            try replaceFutureAirings(channelID: id, engine: engine, fingerprint: fingerprint,
                                     resetStart: previousOverrides == saved.programming.overrides)
        }
    }

    /// Replaces everything after the current airing. The current airing keeps playing.
    func rebuild(channelID: Int, context: ExpansionContext? = nil, resetStart: Bool = true) throws {
        guard let engine = try channelEngine(channelID, context: context), !engine.needsRepair else { return }
        try db.transaction {
            try replaceFutureAirings(channelID: channelID, engine: engine, fingerprint: engine.fingerprint, resetStart: resetStart)
        }
    }

    /// The caller holds the database transaction for this replacement.
    private func replaceFutureAirings(channelID: Int, engine: ScheduleEngine, fingerprint: String, resetStart: Bool) throws {
        let now = nowSeconds
        let current = try db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ? ORDER BY start DESC LIMIT 1", channelID, now, now).first.map(Self.draft)
        let state = current?.cursor.flatMap { try? JSONDecoder().decode(ScheduleEngine.State.self, from: Data($0.utf8)) }
        let preserve = current?.airingKind == "offAir" ? now : max(now, (state?.commitThrough ?? 0) - 1)
        if current?.airingKind == "offAir" {
            try db.run("UPDATE airings SET end = ? WHERE channel_id = ? AND start <= ? AND end > ?", now, channelID, now, now)
        }
        try db.run("DELETE FROM airings WHERE channel_id = ? AND start > ?", channelID, preserve)
        let resume = try lastAiring(channelID: channelID)
        let start = max(resume?.end ?? 0, PlayoutBuilder.halfHour(before: now))
        try insert(engine.build(from: start, until: now + PlayoutBuilder.horizon, resume: resume, resetStart: resetStart), channelID: channelID)
        try db.run("UPDATE channels SET program_hash = ? WHERE id = ?", fingerprint, channelID)
    }

    private func storedFingerprint(channelID: Int) throws -> String? {
        try db.query("SELECT program_hash FROM channels WHERE id = ?", channelID).first?.string("program_hash")
    }

    /// Extends the playout to the 7-day horizon, or rebuilds it when the program list changed.
    func refresh(channelID: Int, context: ExpansionContext? = nil) throws {
        // Unrepaired retired settings: neither rebuild nor extend from a partial program list.
        guard let engine = try channelEngine(channelID, context: context), !engine.needsRepair else { return }
        let stored = try storedFingerprint(channelID: channelID)
        let now = nowSeconds
        guard stored == engine.fingerprint, let last = try lastAiring(channelID: channelID), last.end > now else {
            try rebuild(channelID: channelID, context: context)
            return
        }
        try db.transaction {
            try insert(engine.build(from: last.end, until: now + PlayoutBuilder.horizon, resume: last), channelID: channelID)
            try db.run("DELETE FROM airings WHERE channel_id = ? AND end < ?", channelID, now - Self.retention)
        }
    }

    /// After a sync or at 3:00 AM. One rule index serves every channel.
    func refreshAll() throws {
        let context = ExpansionContext(db: db)
        for row in try db.query("SELECT id FROM channels ORDER BY number") {
            try refresh(channelID: row.int("id")!, context: context)
        }
    }

    /// Channels that use a PrimeTime collection, after it was saved or deleted.
    func rebuild(channelIDs: [Int]) throws {
        let context = ExpansionContext(db: db)
        for id in channelIDs { try rebuild(channelID: id, context: context) }
    }

    private func lastAiring(channelID: Int) throws -> AiringDraft? {
        try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start DESC LIMIT 1", channelID).first.map(Self.draft)
    }

    static func draft(_ row: Row) -> AiringDraft {
        var value = AiringDraft(start: row.int("start")!, end: row.int("end")!, itemID: row.int("item_id") ?? 0,
                                seqIndex: row.int("seq_index")!, seqDay: row.string("seq_day"))
        value.airingKind = row.string("airing_kind") ?? "program"
        value.inPoint = row.double("in_point") ?? 0; value.outPoint = row.double("out_point")
        value.guideGroup = row.string("guide_group"); value.guideTitle = row.string("guide_title")
        value.guideHidden = row.bool("guide_hidden") ?? false; value.loop = row.bool("loop") ?? false
        value.cursor = row.string("cursor")
        return value
    }

    private func insert(_ drafts: [AiringDraft], channelID: Int) throws {
        for draft in drafts {
            try db.run("""
                INSERT INTO airings (channel_id, start, end, item_id, seq_index, seq_day, airing_kind, in_point, out_point,
                  guide_group, guide_title, guide_hidden, loop, cursor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, channelID, draft.start, draft.end, draft.itemID == 0 ? nil as Int? : draft.itemID, draft.seqIndex, draft.seqDay,
                draft.airingKind, draft.inPoint, draft.outPoint, draft.guideGroup, draft.guideTitle, draft.guideHidden, draft.loop, draft.cursor)
        }
    }

    // MARK: Previews

    /// The next airings an unsaved draft would produce, starting where a save would rebuild from.
    func preview(channelID: Int?, mode: OrderMode, entries: [ChannelEntry], follow: Bool = true,
                 programming: ChannelProgramming = ChannelProgramming(), date: Date? = nil, count: Int = 10) throws -> [AiringDraft] {
        let now = nowSeconds
        var programming = programming
        try programming.validate(entries: entries, simpleOrder: mode)
        let draft = ChannelDraft(name: "Preview", orderMode: mode, entries: entries, followCollectionOrder: follow, programming: programming)
        let engine = try ScheduleEngine.load(channelID: channelID ?? 0, draft: draft, db: db, calendar: calendar)
        let selectedStart = date.map { calendar.startOfDay(for: $0) }
        let today = calendar.startOfDay(for: self.now())
        if let selectedStart, let latest = calendar.date(byAdding: .year, value: 1, to: today), selectedStart > latest {
            throw ChannelValidationError(description: "Preview dates can be up to one year ahead.")
        }
        let overridesChanged = try channelID.flatMap { try ChannelStore(db: db).draft(id: $0) }?.programming.overrides != programming.overrides
        var resume: AiringDraft?
        var kept: [AiringDraft] = []
        // Forecast an upcoming date from the same preserved cursor a save will use.
        // Starting the selected day with an empty cursor would show the wrong episodes.
        if (selectedStart == nil || selectedStart! >= today), let channelID, let row = try db.query(
            "SELECT * FROM airings WHERE channel_id = ? AND start <= ? ORDER BY start DESC LIMIT 1", channelID, now).first {
            var airing = Self.draft(row)
            let state = airing.cursor.flatMap { try? JSONDecoder().decode(ScheduleEngine.State.self, from: Data($0.utf8)) }
            if airing.airingKind == "offAir" { airing.end = min(airing.end, now) }
            else if airing.end > now {
                kept = try db.query("SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start", channelID, now,
                                    max(airing.end, state?.commitThrough ?? 0)).map(Self.draft)
                for index in kept.indices { kept[index].preservedInPreview = true }
                airing = kept.last ?? airing
            }
            resume = airing
        }
        let selectedSeconds = selectedStart.map { Int($0.timeIntervalSince1970) }
        let start = resume.map { max($0.end, PlayoutBuilder.halfHour(before: now)) }
            ?? selectedSeconds ?? PlayoutBuilder.halfHour(before: now)
        let end = selectedStart.flatMap { calendar.date(byAdding: .day, value: 1, to: $0) }.map { Int($0.timeIntervalSince1970) }
            ?? start + 86_400
        func selected(_ airing: AiringDraft) -> Bool {
            selectedSeconds == nil || (airing.end > selectedSeconds! && airing.start < end)
        }
        var result = Array(kept.filter(selected).prefix(count))
        var cursor = resume, position = start, reset = !overridesChanged
        // Roll the cursor forward one local day at a time; never retain a year of forecast rows.
        while position < end && result.count < count {
            let day = calendar.startOfDay(for: Date(timeIntervalSince1970: Double(position)))
            let next = calendar.date(byAdding: .day, value: 1, to: day).map { Int($0.timeIntervalSince1970) } ?? end
            let chunk = engine.build(from: position, until: min(end, next), resume: cursor, resetStart: reset)
            result += chunk.lazy.filter(selected).prefix(count - result.count)
            guard let last = chunk.last, last.end > position else { break }
            cursor = last; position = last.end; reset = false
        }
        return result
    }
}
