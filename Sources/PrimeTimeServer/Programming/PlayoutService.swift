import Foundation
import PrimeTimeCore

/// Owns the `airings` table. Saving a channel rebuilds it from the end of the current airing; a sync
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

    private func channelBuilder(_ id: Int, context: ExpansionContext? = nil) throws -> PlayoutBuilder? {
        guard let row = try db.query("SELECT order_mode, follow_collection_order FROM channels WHERE id = ?", id).first else { return nil }
        let mode = OrderMode(rawValue: row.string("order_mode") ?? "") ?? .custom
        return try builder(channelID: id, mode: mode, entries: ChannelStore(db: db).entries(channelID: id),
                           follow: row.bool("follow_collection_order") ?? true, context: context)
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

    /// Replaces everything after the current airing. The current airing keeps playing.
    func rebuild(channelID: Int, context: ExpansionContext? = nil) throws {
        guard let builder = try channelBuilder(channelID, context: context) else { return }
        let now = nowSeconds
        try db.transaction {
            try db.run("DELETE FROM airings WHERE channel_id = ? AND start > ?", channelID, now)
            let resume = try lastAiring(channelID: channelID)
            let start = max(resume?.end ?? 0, PlayoutBuilder.halfHour(before: now))
            try insert(builder.build(from: start, until: now + PlayoutBuilder.horizon, resume: resume), channelID: channelID)
            try db.run("UPDATE channels SET program_hash = ? WHERE id = ?", Self.hash(builder), channelID)
        }
    }

    /// Extends the playout to the 7-day horizon, or rebuilds it when the program list changed.
    func refresh(channelID: Int, context: ExpansionContext? = nil) throws {
        guard let builder = try channelBuilder(channelID, context: context) else { return }
        let stored = try db.query("SELECT program_hash FROM channels WHERE id = ?", channelID).first?.string("program_hash")
        let now = nowSeconds
        guard stored == Self.hash(builder), let last = try lastAiring(channelID: channelID), last.end > now else {
            try rebuild(channelID: channelID, context: context)
            return
        }
        try db.transaction {
            try insert(builder.build(from: last.end, until: now + PlayoutBuilder.horizon, resume: last), channelID: channelID)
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
        try db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start DESC LIMIT 1", channelID).first.map {
            AiringDraft(start: $0.int("start")!, end: $0.int("end")!, itemID: $0.int("item_id")!,
                        seqIndex: $0.int("seq_index")!, seqDay: $0.string("seq_day"))
        }
    }

    private func insert(_ drafts: [AiringDraft], channelID: Int) throws {
        for draft in drafts {
            try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index, seq_day) VALUES (?, ?, ?, ?, ?, ?)",
                       channelID, draft.start, draft.end, draft.itemID, draft.seqIndex, draft.seqDay)
        }
    }

    // MARK: Previews

    /// The next airings an unsaved draft would produce, starting where a save would rebuild from.
    func preview(channelID: Int?, mode: OrderMode, entries: [ChannelEntry], follow: Bool = true, count: Int = 10) throws -> [AiringDraft] {
        let now = nowSeconds
        let builder = try builder(channelID: channelID ?? 0, mode: mode, entries: entries, follow: follow)
        var resume: AiringDraft?
        var current: AiringDraft?
        if let channelID, let row = try db.query(
            "SELECT * FROM airings WHERE channel_id = ? AND start <= ? ORDER BY start DESC LIMIT 1", channelID, now).first {
            let airing = AiringDraft(start: row.int("start")!, end: row.int("end")!, itemID: row.int("item_id")!,
                                     seqIndex: row.int("seq_index")!, seqDay: row.string("seq_day"))
            resume = airing
            if airing.end > now { current = airing }
        }
        let start = max(resume?.end ?? 0, PlayoutBuilder.halfHour(before: now))
        var result = current.map { [$0] } ?? []
        // Build a day at a time until there are enough airings.
        var until = start + 86_400
        while result.count < count && until <= start + PlayoutBuilder.horizon {
            result = (current.map { [$0] } ?? []) + builder.build(from: start, until: until, resume: resume)
            until += 86_400
        }
        return Array(result.prefix(count))
    }
}
