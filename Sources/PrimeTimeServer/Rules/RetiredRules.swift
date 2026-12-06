import Foundation
import PrimeTimeCore

// Retired watch-history rules (2026-12-04 Live TV overhaul). PrimeTime no longer filters by Watched or Unwatched
// or sorts by Date Watched. Saved channels and collections that used them keep the ordered result they last
// resolved to, captured once at the upgrade from the library cache as it was, until the operator saves a
// supported replacement. A retired configuration is never re-evaluated, in whole or in part. Without a captured
// result it needs repair, and channels that depend on it keep their committed airings.

/// A captured result: collection entries in shelf order (empty for a channel rule entry) and the play order.
struct LegacySnapshot: Codable, Sendable, Equatable {
    struct Entry: Codable, Sendable, Equatable {
        var kind: EntryKind
        var refID: Int
        var hand: Bool
        var rule: Bool
    }

    var entries: [Entry] = []
    var itemIDs: [Int]
    var fromRule = 0
    var live: [String] = []
}

/// The retired settings a saved configuration uses and the result it keeps, if one was captured.
struct LegacyResult: Sendable, Equatable {
    var reasons: [String]
    /// nil: nothing was captured, so the configuration needs repair.
    var snapshot: LegacySnapshot?
    var capturedAt: String?
}

/// How a configuration that uses retired settings reads back: `retained` plays its captured result,
/// `needsRepair` has none and plays nothing new.
struct RetiredSettingsStatus: Codable, Sendable, Equatable {
    /// watchedFilter and/or dateWatchedSort
    var reasons: [String]
    /// retained or needsRepair
    var state: String
    var capturedAt: String?
    var itemCount: Int?
    var message: String

    init(_ legacy: LegacyResult) {
        reasons = legacy.reasons
        capturedAt = legacy.capturedAt
        itemCount = legacy.snapshot?.itemIDs.count
        let what = Self.describe(legacy.reasons)
        if legacy.snapshot != nil {
            state = "retained"
            message = "\(what) was removed. PrimeTime keeps the order it last resolved to until you choose a replacement."
        } else {
            state = "needsRepair"
            message = "\(what) was removed and no earlier result was saved. Choose a replacement; scheduled airings stay as they are until then."
        }
    }

    static func describe(_ reasons: [String]) -> String {
        switch (reasons.contains(RetiredRules.watchedFilter), reasons.contains(RetiredRules.dateWatchedSort)) {
        case (true, true): "The Watched filter and the Date Watched sort"
        case (false, true): "The Date Watched sort"
        default: "The Watched filter"
        }
    }
}

enum RetiredRules {
    static let watchedFilter = "watchedFilter"
    static let dateWatchedSort = "dateWatchedSort"
    static let fieldKeys: Set<String> = ["watched"]
    static let keywords: Set<String> = ["WATCHED", "UNWATCHED", "PLAYED", "UNPLAYED"]
    /// Written by migration 11 and cleared once the capture has run, so a crash in between retries it.
    static let captureSetting = "retiredRuleCapture"

    static let saveMessage = "Watched and Unwatched filters and the Date Watched sort were removed. Choose a supported rule and sort."

    // MARK: Fingerprints

    private static func canonical(_ value: some Encodable) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return String(decoding: (try? encoder.encode(value)) ?? Data(), as: UTF8.self)
    }

    /// A channel rule entry's identity: the rule and the item types it looks at.
    static func fingerprint(rule: SmartRule, types: [RuleItemType]?) -> String {
        struct Key: Encodable { var rule: SmartRule; var types: [RuleItemType] }
        return String(stableHash(canonical(Key(rule: rule, types: types ?? RuleItemType.channelDefault))), radix: 16)
    }

    /// Everything that decides a collection's members and order. Title, artwork and playback settings are not part of it.
    static func fingerprint(collection draft: CollectionDraft) -> String {
        struct Key: Encodable {
            var entries: [CollectionEntry]; var rule: SmartRule?; var ruleTypes: [RuleItemType]; var sortBy: String; var direction: String
        }
        return String(stableHash(canonical(Key(entries: draft.entries, rule: draft.rule, ruleTypes: draft.ruleTypes,
                                                 sortBy: draft.sortBy.rawValue, direction: draft.direction))), radix: 16)
    }

    static func usesRetiredTerms(_ entry: ChannelEntry) -> Bool {
        entry.kind == .rule && entry.rule.map(RuleExpression.usesRetiredTerms) == true
    }

    // MARK: Stored results

    static func collection(id: Int, draft: CollectionDraft, db: Database) throws -> LegacyResult {
        let reasons = draft.retiredReasons
        guard let row = try db.query("SELECT * FROM retired_rule_results WHERE scope = 'collection' AND key = ?", String(id)).first,
              row.string("fingerprint") == fingerprint(collection: draft) else {
            return LegacyResult(reasons: reasons, snapshot: nil, capturedAt: nil)
        }
        return LegacyResult(reasons: reasons, snapshot: snapshot(row), capturedAt: row.string("captured_at"))
    }

    static func ruleEntry(_ entry: ChannelEntry, db: Database) throws -> LegacyResult {
        guard let rule = entry.rule else { return LegacyResult(reasons: [watchedFilter], snapshot: nil, capturedAt: nil) }
        let key = fingerprint(rule: rule, types: entry.ruleTypes)
        guard let row = try db.query("SELECT * FROM retired_rule_results WHERE scope = 'rule' AND key = ?", key).first else {
            return LegacyResult(reasons: [watchedFilter], snapshot: nil, capturedAt: nil)
        }
        return LegacyResult(reasons: [watchedFilter], snapshot: snapshot(row), capturedAt: row.string("captured_at"))
    }

    private static func snapshot(_ row: Row) -> LegacySnapshot? {
        row.string("result").flatMap { try? JSONDecoder().decode(LegacySnapshot.self, from: Data($0.utf8)) }
    }

    static func removeCollection(id: Int, db: Database) throws {
        try db.run("DELETE FROM retired_rule_results WHERE scope = 'collection' AND key = ?", String(id))
    }

    /// Readback for a channel entry: nil unless it, or the PrimeTime collection it names, uses retired settings.
    static func status(of entry: ChannelEntry, db: Database) throws -> RetiredSettingsStatus? {
        switch entry.kind {
        case .rule:
            return usesRetiredTerms(entry) ? RetiredSettingsStatus(try ruleEntry(entry, db: db)) : nil
        case .primeCollection:
            return try CollectionStore(db: db).draft(id: entry.refID)?.legacy.map(RetiredSettingsStatus.init)
        default:
            return nil
        }
    }

    // MARK: Upgrade capture

    /// Runs after the migrations when migration 11 asked for it: records each retired configuration's ordered result from
    /// the cached library, with the old meaning of Watched and Date Watched. Unknown personal data records no result.
    static func captureIfPending(_ db: Database, now: String = ISO8601DateFormatter().string(from: Date())) throws {
        guard try db.query("SELECT value FROM settings WHERE key = ?", captureSetting).first != nil else { return }
        try db.transaction {
            let known = try PersonalDataCache(db: db).state() == .ready
                && !db.query("SELECT 1 FROM items WHERE missing = 0 LIMIT 1").isEmpty
            let index = try RuleIndex.loadFresh(db)
            let store = CollectionStore(db: db)
            for row in try db.query("SELECT id FROM collections ORDER BY id") {
                let id = row.int("id")!
                guard let draft = try store.draft(id: id), !draft.retiredReasons.isEmpty else { continue }
                let snapshot = known ? store.captureLegacy(draft, index: index) : nil
                try insert(db, scope: "collection", key: String(id), fingerprint: fingerprint(collection: draft),
                           reasons: draft.retiredReasons, original: draft, snapshot: snapshot, now: now)
            }
            for row in try db.query("SELECT rule, rule_types FROM channel_entries WHERE kind = 'rule' AND rule IS NOT NULL") {
                let decoder = JSONDecoder()
                guard let rule = row.string("rule").flatMap({ try? decoder.decode(SmartRule.self, from: Data($0.utf8)) }),
                      RuleExpression.usesRetiredTerms(rule) else { continue }
                let types = row.string("rule_types").flatMap { try? decoder.decode([RuleItemType].self, from: Data($0.utf8)) }
                var snapshot: LegacySnapshot?
                if known, let node = try? RuleExpression.node(for: rule, allowRetired: true) {
                    let matches = index.evaluate(node, types: types ?? RuleItemType.channelDefault)
                    snapshot = LegacySnapshot(itemIDs: matches.flatMap { index.leaves(of: $0) })
                }
                struct Original: Encodable { var rule: SmartRule; var ruleTypes: [RuleItemType]? }
                try insert(db, scope: "rule", key: fingerprint(rule: rule, types: types), fingerprint: fingerprint(rule: rule, types: types),
                           reasons: [watchedFilter], original: Original(rule: rule, ruleTypes: types), snapshot: snapshot, now: now)
            }
            try db.run("DELETE FROM settings WHERE key = ?", captureSetting)
        }
    }

    private static func insert(_ db: Database, scope: String, key: String, fingerprint: String, reasons: [String],
                               original: some Encodable, snapshot: LegacySnapshot?, now: String) throws {
        // A result is captured once; a retried capture never replaces one.
        try db.run("""
            INSERT OR IGNORE INTO retired_rule_results (scope, key, fingerprint, reasons, original, result, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """, scope, key, fingerprint, canonical(reasons), canonical(original), snapshot.map(canonical), now)
    }
}
