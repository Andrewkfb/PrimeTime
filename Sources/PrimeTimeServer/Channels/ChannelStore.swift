import Foundation
import Hummingbird
import PrimeTimeCore

/// The body of a channel create or save. Edits stay a draft in the admin until they're sent.
struct ChannelDraft: Codable, Sendable, Equatable {
    var name: String
    var number: Int?
    var logoURL: String?
    var favorite: Bool = false
    var orderMode: OrderMode = .custom
    var groupIDs: [Int] = []
    var entries: [ChannelEntry] = []
    /// Each collection plays in its own order as one block (on by default).
    var followCollectionOrder = true
    var programming = ChannelProgramming()
    var liveCreator: LiveCreator?

    init(name: String, number: Int? = nil, logoURL: String? = nil, favorite: Bool = false, orderMode: OrderMode = .custom,
         groupIDs: [Int] = [], entries: [ChannelEntry] = [], followCollectionOrder: Bool = true,
         programming: ChannelProgramming = ChannelProgramming(), liveCreator: LiveCreator? = nil) {
        self.name = name
        self.number = number
        self.logoURL = logoURL
        self.favorite = favorite
        self.orderMode = orderMode
        self.groupIDs = groupIDs
        self.entries = entries
        self.followCollectionOrder = followCollectionOrder
        self.programming = programming
        self.liveCreator = liveCreator
    }

    // Only the name is required; everything else has a default.
    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.init(name: try container.decode(String.self, forKey: .name),
                  number: try container.decodeIfPresent(Int.self, forKey: .number),
                  logoURL: try container.decodeIfPresent(String.self, forKey: .logoURL),
                  favorite: try container.decodeIfPresent(Bool.self, forKey: .favorite) ?? false,
                  orderMode: try container.decodeIfPresent(OrderMode.self, forKey: .orderMode) ?? .custom,
                  groupIDs: try container.decodeIfPresent([Int].self, forKey: .groupIDs) ?? [],
                  entries: try container.decodeIfPresent([ChannelEntry].self, forKey: .entries) ?? [],
                  followCollectionOrder: try container.decodeIfPresent(Bool.self, forKey: .followCollectionOrder) ?? true,
                  programming: try container.decodeIfPresent(ChannelProgramming.self, forKey: .programming) ?? ChannelProgramming(),
                  liveCreator: try container.decodeIfPresent(LiveCreator.self, forKey: .liveCreator))
    }
}

struct EntryInfo: Codable, Sendable {
    var kind: EntryKind
    var refID: Int
    var rule: SmartRule?
    var ruleTypes: [RuleItemType]?
    var title: String
    var subtitle: String?
    var imageURL: String?
    /// Playable items it contributes.
    var playableCount: Int
    /// ok, empty (nothing playable) or missing (gone from the library)
    var status: String
    /// Set when the entry, or the PrimeTime collection it names, uses a removed Watched filter or Date Watched sort.
    var retired: RetiredSettingsStatus?
    /// The retired status's message for a rule entry, shown as the rule's problem.
    var ruleError: String?
}

struct ChannelDetail: ResponseCodable, Sendable {
    var channel: ChannelSummary
    /// The linked logo URL, if one is set (an uploaded logo wins).
    var customLogoURL: String?
    var hasUploadedLogo: Bool
    var entries: [EntryInfo]
    var followCollectionOrder: Bool
    /// Today's shuffle seed, for Random channels.
    var randomSeed: String?
    var programming: ChannelProgramming
    var liveCreator: LiveCreator?
    var liveStatus: LiveStatus?
}

struct ChannelValidationError: Error, CustomStringConvertible {
    let description: String
}

struct ChannelStore {
    let db: Database

    static let maxNumber = 999

    // MARK: Reading

    func summaries() throws -> [ChannelSummary] {
        let groups = try db.query("SELECT channel_id, group_id FROM channel_group_members ORDER BY group_id")
        var groupIDs: [Int: [Int]] = [:]
        for row in groups { groupIDs[row.int("channel_id")!, default: []].append(row.int("group_id")!) }
        return try db.query("""
            SELECT c.*, (SELECT COUNT(*) FROM channel_entries e WHERE e.channel_id = c.id) AS entry_count
            FROM channels c ORDER BY number
            """).map { summary($0, groups: groupIDs[$0.int("id")!] ?? []) }
    }

    func summary(id: Int) throws -> ChannelSummary? {
        try summaries().first { $0.id == id }
    }

    private func summary(_ row: Row, groups: [Int]) -> ChannelSummary {
        let id = row.int("id")!
        let logo: String
        if let file = row.string("logo_file") {
            logo = "/api/channels/\(id)/logo?v=\(stableHash(file + (row.string("updated_at") ?? "")) % 1_000_000)"
        } else if let url = row.string("logo_url"), !url.isEmpty {
            logo = url
        } else {
            logo = "/api/channels/\(id)/logo"
        }
        return ChannelSummary(id: id, number: row.int("number")!, name: row.string("name")!, logoURL: logo,
                              favorite: row.bool("favorite") ?? false, groupIDs: groups,
                              orderMode: OrderMode(rawValue: row.string("order_mode") ?? "") ?? .custom,
                              entryCount: row.int("entry_count") ?? 0)
    }

    func entries(channelID: Int) throws -> [ChannelEntry] {
        let decoder = JSONDecoder()
        return try db.query("SELECT kind, ref_id, rule, rule_types FROM channel_entries WHERE channel_id = ? ORDER BY position",
                            channelID).compactMap {
            guard let kind = EntryKind(rawValue: $0.string("kind") ?? "") else { return nil }
            return ChannelEntry(kind: kind, refID: $0.int("ref_id")!,
                                rule: $0.string("rule").flatMap { try? decoder.decode(SmartRule.self, from: Data($0.utf8)) },
                                ruleTypes: $0.string("rule_types").flatMap { try? decoder.decode([RuleItemType].self, from: Data($0.utf8)) })
        }
    }

    func followsCollectionOrder(channelID: Int) throws -> Bool {
        try db.query("SELECT follow_collection_order FROM channels WHERE id = ?", channelID).first?.bool("follow_collection_order") ?? true
    }

    func detail(id: Int, seedDay: String?) throws -> ChannelDetail? {
        guard let row = try db.query("""
            SELECT c.*, (SELECT COUNT(*) FROM channel_entries e WHERE e.channel_id = c.id) AS entry_count
            FROM channels c WHERE id = ?
            """, id).first else { return nil }
        let groups = try db.query("SELECT group_id FROM channel_group_members WHERE channel_id = ? ORDER BY group_id", id)
            .compactMap { $0.int("group_id") }
        let channel = summary(row, groups: groups)
        let context = ExpansionContext(db: db)
        return ChannelDetail(
            channel: channel, customLogoURL: row.string("logo_url"), hasUploadedLogo: row.string("logo_file") != nil,
            entries: try entries(channelID: id).map { try describe($0, follow: row.bool("follow_collection_order") ?? true, context: context) },
            followCollectionOrder: row.bool("follow_collection_order") ?? true,
            randomSeed: channel.orderMode == .random ? seedDay.map { String(dailySeed(channelID: id, day: $0), radix: 16) } : nil,
            programming: try programming(row), liveCreator: liveCreator(row), liveStatus: nil)
    }

    func liveCreator(channelID: Int) throws -> LiveCreator? {
        try db.query("SELECT live_url, live_quality FROM channels WHERE id = ?", channelID).first.flatMap(liveCreator)
    }

    private func liveCreator(_ row: Row) -> LiveCreator? {
        guard let url = row.string("live_url"), !url.isEmpty else { return nil }
        return try? LiveCreator(url: url, quality: LiveQuality(rawValue: row.string("live_quality") ?? "best") ?? .best)
    }

    func liveChannels() throws -> [(Int, LiveCreator)] {
        try db.query("SELECT id, live_url, live_quality FROM channels WHERE live_url IS NOT NULL").compactMap { row in
            liveCreator(row).map { (row.int("id")!, $0) }
        }
    }

    private func programming(_ row: Row) throws -> ChannelProgramming {
        try JSONDecoder().decode(ChannelProgramming.self, from: Data((row.string("programming") ?? "{}").utf8))
    }

    /// Title, artwork and status for an entry, as the editor shows it.
    func describe(_ entry: ChannelEntry, follow: Bool = true, context: ExpansionContext? = nil) throws -> EntryInfo {
        let playable = try ProgramList.expand([entry], db: db, followCollectionOrder: follow, context: context).count
        let retired = try RetiredRules.status(of: entry, db: db)
        func info(_ title: String, _ subtitle: String?, image: Int?, missing: Bool) -> EntryInfo {
            EntryInfo(kind: entry.kind, refID: entry.refID, rule: entry.rule, ruleTypes: entry.ruleTypes, title: title, subtitle: subtitle,
                      imageURL: image.map { "/api/images/items/\($0)" }, playableCount: playable,
                      status: missing ? "missing" : playable == 0 ? "empty" : "ok", retired: retired,
                      ruleError: entry.kind == .rule ? retired?.message : nil)
        }
        switch entry.kind {
        case .movie, .series, .episode, .video:
            guard let row = try db.query("""
                SELECT i.id, i.title, i.year, i.missing, i.season_number, i.episode_number, s.title AS series_title,
                  (SELECT COUNT(*) FROM items e WHERE e.series_id = i.id AND e.kind = 'episode' AND e.missing = 0) AS episodes
                FROM items i LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ?
                """, entry.refID).first else { return info("Removed item", nil, image: nil, missing: true) }
            var subtitle: String?
            switch entry.kind {
            case .movie: subtitle = row.int("year").map(String.init)
            case .series:
                let episodes = row.int("episodes") ?? 0
                subtitle = episodes == 1 ? "1 episode" : "\(episodes) episodes"
            case .episode:
                let code = [row.int("season_number").map { "S\($0)" }, row.int("episode_number").map { "E\($0)" }].compactMap { $0 }.joined()
                subtitle = [row.string("series_title"), code.isEmpty ? nil : code].compactMap { $0 }.joined(separator: " · ")
            default: subtitle = nil
            }
            return info(row.string("title") ?? "", subtitle, image: row.int("id"), missing: row.bool("missing") ?? false)
        case .videoGroup:
            guard let row = try db.query("""
                SELECT g.name, g.missing, \(LibrarySQL.firstVideo)
                FROM video_groups g WHERE g.id = ?
                """, entry.refID).first else { return info("Removed group", nil, image: nil, missing: true) }
            return info(row.string("name") ?? "", "\(playable) videos", image: row.int("first_video"), missing: row.bool("missing") ?? false)
        case .collection:
            guard let row = try db.query("SELECT title, missing FROM provider_collections WHERE id = ?", entry.refID).first else {
                return info("Removed collection", nil, image: nil, missing: true)
            }
            return info(row.string("title") ?? "", "Jellyfin collection · \(playable) items", image: nil, missing: row.bool("missing") ?? false)
        case .primeCollection:
            guard let row = try db.query("SELECT title FROM collections WHERE id = ?", entry.refID).first else {
                return info("Removed collection", nil, image: nil, missing: true)
            }
            return info(row.string("title") ?? "", "PrimeTime collection · \(playable) items", image: nil, missing: false)
        case .rule:
            return info("Smart Rule", RuleExpression.summary(for: entry.rule), image: nil, missing: false)
        }
    }

    /// Channels whose entries reference an item, group or collection (the library's "Used by").
    func channelsUsing(kind: EntryKind, refID: Int) throws -> [String] {
        try db.query("""
            SELECT DISTINCT c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
            WHERE e.kind = ? AND e.ref_id = ? ORDER BY c.number
            """, kind.rawValue, refID).map { "\($0.int("number")!) \($0.string("name")!)" }
    }

    // MARK: Writing

    func nextFreeNumber() throws -> Int {
        let used = Set(try db.query("SELECT number FROM channels").compactMap { $0.int("number") })
        let highest = used.max() ?? 100
        if used.isEmpty { return 101 }
        if highest < Self.maxNumber { return highest + 1 }
        guard let free = (1...Self.maxNumber).first(where: { !used.contains($0) }) else {
            throw ChannelValidationError(description: "All channel numbers from 1 to 999 are in use.")
        }
        return free
    }

    func validate(_ draft: ChannelDraft, id: Int?) throws -> ChannelDraft {
        var draft = draft
        draft.name = draft.name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !draft.name.isEmpty, draft.name.count <= 80 else {
            throw ChannelValidationError(description: "A channel needs a name of up to 80 characters.")
        }
        let number = try draft.number ?? nextFreeNumber()
        guard (1...Self.maxNumber).contains(number) else {
            throw ChannelValidationError(description: "Channel numbers run from 1 to 999.")
        }
        if let other = try db.query("SELECT id, name FROM channels WHERE number = ?", number).first, other.int("id") != id {
            throw ChannelValidationError(description: "Channel \(number) is already \(other.string("name") ?? "in use").")
        }
        draft.number = number
        if let url = draft.logoURL?.trimmingCharacters(in: .whitespaces), !url.isEmpty {
            guard let components = URLComponents(string: url), ["http", "https"].contains(components.scheme?.lowercased() ?? ""),
                  components.host != nil else {
                throw ChannelValidationError(description: "The logo URL must be an http or https address.")
            }
            draft.logoURL = url
        } else {
            draft.logoURL = nil
        }
        let groups = Set(try db.query("SELECT id FROM channel_groups").compactMap { $0.int("id") })
        guard draft.groupIDs.allSatisfy(groups.contains) else {
            throw ChannelValidationError(description: "One of the channel groups no longer exists.")
        }
        draft.groupIDs = Array(Set(draft.groupIDs)).sorted()
        guard draft.entries.count <= 5000 else { throw ChannelValidationError(description: "Too many entries.") }
        // A saved rule entry that uses a removed Watched filter may stay unchanged; it plays its saved result.
        let saved = try id.map { try entries(channelID: $0) } ?? []
        for entry in draft.entries where entry.kind == .rule {
            guard let rule = entry.rule else { throw ChannelValidationError(description: "A Smart Rule entry needs a rule.") }
            let keep = RetiredRules.usesRetiredTerms(entry) && saved.contains(entry)
            do {
                guard try RuleExpression.node(for: rule, allowRetired: keep) != nil else {
                    throw ChannelValidationError(description: "A Smart Rule needs at least one complete condition.")
                }
            } catch let error as RuleSyntaxError {
                throw ChannelValidationError(description: "Smart Rule: \(error.message)")
            }
        }
        if let creator = draft.liveCreator {
            draft.liveCreator = try LiveCreator(url: creator.url, quality: creator.quality)
            guard draft.liveCreator?.platform == creator.platform else {
                throw ChannelValidationError(description: "The creator URL and platform do not match.")
            }
        }
        try draft.programming.validate(entries: draft.entries, simpleOrder: draft.orderMode)
        return draft
    }

    func create(_ draft: ChannelDraft, now: String) throws -> Int {
        let draft = try validate(draft, id: nil)
        try db.run("""
            INSERT INTO channels (number, name, logo_url, order_mode, favorite, follow_collection_order, created_at, updated_at, programming, live_url, live_platform, live_quality)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, draft.number!, draft.name, draft.logoURL, draft.orderMode.rawValue, draft.favorite, draft.followCollectionOrder, now, now,
            String(decoding: try JSONEncoder().encode(draft.programming), as: UTF8.self), draft.liveCreator?.url,
            draft.liveCreator?.platform.rawValue, draft.liveCreator?.quality.rawValue ?? "best")
        let id = Int(db.lastInsertRowID)
        try writeRelations(id: id, draft: draft)
        return id
    }

    @discardableResult
    func update(id: Int, _ draft: ChannelDraft, now: String) throws -> ChannelDraft {
        let draft = try validate(draft, id: id)
        let changed = try db.run("""
            UPDATE channels SET number = ?, name = ?, logo_url = ?, order_mode = ?, favorite = ?, follow_collection_order = ?,
              updated_at = ?, programming = ?, live_url = ?, live_platform = ?, live_quality = ? WHERE id = ?
            """, draft.number!, draft.name, draft.logoURL, draft.orderMode.rawValue, draft.favorite, draft.followCollectionOrder, now,
            String(decoding: try JSONEncoder().encode(draft.programming), as: UTF8.self), draft.liveCreator?.url,
            draft.liveCreator?.platform.rawValue, draft.liveCreator?.quality.rawValue ?? "best", id)
        guard changed == 1 else { throw HTTPError(.notFound) }
        try writeRelations(id: id, draft: draft)
        return draft
    }

    private func writeRelations(id: Int, draft: ChannelDraft) throws {
        try replaceEntries(channelID: id, draft.entries)
        try db.run("DELETE FROM channel_group_members WHERE channel_id = ?", id)
        for group in draft.groupIDs {
            try db.run("INSERT INTO channel_group_members (channel_id, group_id) VALUES (?, ?)", id, group)
        }
    }

    func replaceEntries(channelID id: Int, _ entries: [ChannelEntry]) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        try db.run("DELETE FROM channel_entries WHERE channel_id = ?", id)
        for (position, entry) in entries.enumerated() {
            let rule = try entry.rule.map { String(decoding: try encoder.encode($0), as: UTF8.self) }
            let types = try entry.ruleTypes.map { String(decoding: try encoder.encode($0), as: UTF8.self) }
            try db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id, rule, rule_types) VALUES (?, ?, ?, ?, ?, ?)",
                       id, position, entry.kind.rawValue, entry.refID, rule, types)
        }
    }

    func draft(id: Int) throws -> ChannelDraft? {
        guard let row = try db.query("SELECT * FROM channels WHERE id = ?", id).first else { return nil }
        let groups = try db.query("SELECT group_id FROM channel_group_members WHERE channel_id = ?", id).compactMap { $0.int("group_id") }
        return ChannelDraft(name: row.string("name")!, number: row.int("number"), logoURL: row.string("logo_url"),
                            favorite: row.bool("favorite") ?? false,
                            orderMode: OrderMode(rawValue: row.string("order_mode") ?? "") ?? .custom,
                            groupIDs: groups, entries: try entries(channelID: id),
                            followCollectionOrder: row.bool("follow_collection_order") ?? true, programming: try programming(row),
                            liveCreator: liveCreator(row))
    }

    func setFavorite(id: Int, _ favorite: Bool, now: String) throws -> Bool {
        try db.run("UPDATE channels SET favorite = ?, updated_at = ? WHERE id = ?", favorite, now, id) == 1
    }

    func setLogoFile(id: Int, _ file: String?, now: String) throws {
        try db.run("UPDATE channels SET logo_file = ?, updated_at = ? WHERE id = ?", file, now, id)
    }

    func logoFile(id: Int) throws -> String? {
        try db.query("SELECT logo_file FROM channels WHERE id = ?", id).first?.string("logo_file")
    }

    // MARK: Groups

    func groups() throws -> [ChannelGroupInfo] {
        try db.query("""
            SELECT g.id, g.name, COUNT(m.channel_id) AS n FROM channel_groups g
            LEFT JOIN channel_group_members m ON m.group_id = g.id GROUP BY g.id ORDER BY g.name COLLATE NOCASE
            """).map { ChannelGroupInfo(id: $0.int("id")!, name: $0.string("name")!, channelCount: $0.int("n") ?? 0) }
    }

    func createGroup(name: String) throws -> ChannelGroupInfo {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, name.count <= 40 else {
            throw ChannelValidationError(description: "A group needs a name of up to 40 characters.")
        }
        return try db.withLock {
        if let existing = try db.query("SELECT id, name FROM channel_groups WHERE name = ? COLLATE NOCASE", name).first {
            return ChannelGroupInfo(id: existing.int("id")!, name: existing.string("name")!, channelCount: 0)
        }
        let id = try db.insert("INSERT INTO channel_groups (name) VALUES (?)", name)
        return ChannelGroupInfo(id: Int(id), name: name, channelCount: 0)
        }
    }

    // MARK: Renumbering

    struct RenumberChange: Codable, Sendable, Equatable {
        var channelID: Int
        var name: String
        var from: Int
        var to: Int
        /// The other channel already using `to`, if any.
        var conflict: String?
    }

    /// Numbers the group's channels (in their current order) from `start` in `step`s.
    func renumberPlan(groupID: Int?, start: Int, step: Int) throws -> [RenumberChange] {
        let all = try summaries()
        let targets = all.filter { groupID == nil || $0.groupIDs.contains(groupID!) }
        let moving = Set(targets.map(\.id))
        let staying = Dictionary(all.filter { !moving.contains($0.id) }.map { ($0.number, $0.name) }, uniquingKeysWith: { a, _ in a })
        return targets.enumerated().map { index, channel in
            let to = start + index * step
            let conflict: String? = to > Self.maxNumber ? "beyond 999" : staying[to].map { "\(to) \($0)" }
            return RenumberChange(channelID: channel.id, name: channel.name, from: channel.number, to: to, conflict: conflict)
        }
    }

    func applyRenumber(_ changes: [RenumberChange], now: String) throws {
        // Move out of the way first so swaps don't trip the UNIQUE constraint.
        for change in changes { try db.run("UPDATE channels SET number = ? WHERE id = ?", -change.channelID, change.channelID) }
        for change in changes { try db.run("UPDATE channels SET number = ?, updated_at = ? WHERE id = ?", change.to, now, change.channelID) }
    }
}
