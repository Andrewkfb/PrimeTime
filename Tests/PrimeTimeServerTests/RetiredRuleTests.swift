import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

// Retired Watched / Unwatched filters and the Date Watched sort (2026-12-04 overhaul, section 9).

private func json(_ value: some Encodable) throws -> ByteBuffer {
    ByteBuffer(data: try JSONEncoder().encode(value))
}

private func decode<T: Decodable>(_ type: T.Type, _ response: TestResponse) throws -> T {
    try JSONDecoder().decode(T.self, from: Data(response.body.readableBytesView))
}

private func ruleJSON(_ rule: SmartRule) throws -> String {
    let encoder = JSONEncoder()
    encoder.outputFormatting = .sortedKeys
    return String(decoding: try encoder.encode(rule), as: UTF8.self)
}

/// Puts the database back to schema 10, as a tester install was before this upgrade.
private func rewindToBeforeRetirement(_ db: Database) throws {
    try db.execute("DROP TABLE retired_rule_results; DELETE FROM schema_migrations WHERE version >= 11")
}

private func airings(_ db: Database, channel: Int, from: Int) throws -> [String] {
    try db.query("SELECT id, start, end, item_id FROM airings WHERE channel_id = ? AND end > ? ORDER BY start", channel, from).map {
        "\($0.int("id")!):\($0.int("start")!):\($0.int("end")!):\($0.int("item_id") ?? 0)"
    }
}

@Test func retiredWatchTermsAreRejectedForNewRulesIncludingNestedAndRows() throws {
    for (text, position) in [("WATCHED", 1), (#"MOVIE AND UNWATCHED"#, 11), (#"GENRE "A" AND NOT (YEAR "1990" OR UNPLAYED)"#, 35),
                             (#"(PLAYED)"#, 2)] {
        do {
            _ = try RuleExpression.parse(text)
            Issue.record("\(text) parsed")
        } catch {
            #expect(error.position == position, "\(text)")
            #expect(error.message.contains("was removed"))
        }
    }
    // Saved rules are still read for the upgrade, and quoted text is just text.
    let nested = SmartRule(expr: #"GENRE "A" AND NOT (YEAR "1990" OR UNWATCHED)"#)
    #expect(RuleExpression.usesRetiredTerms(nested))
    #expect(!RuleExpression.usesRetiredTerms(SmartRule(expr: #"TITLE "Watched" OR GENRE "Unwatched""#)))
    #expect(try RuleExpression.node(for: nested, allowRetired: true) != nil)
    #expect(throws: RuleSyntaxError.self) { try RuleExpression.node(for: nested) }

    let rows = SmartRule(rows: [RuleRow(field: "genre", op: "any", value: .list(["A"])), RuleRow(field: "watched", op: "isNot", value: .bool(true))])
    #expect(RuleExpression.usesRetiredTerms(rows))
    #expect(throws: RuleSyntaxError.self) { try RuleExpression.node(for: rows) }
    // Summaries and Advanced Mode text still describe the saved rule.
    #expect(RuleExpression.summary(for: rows) == "Genre is A · Unwatched")
    #expect(RuleExpression.expression(for: rows) == #"GENRE "A" AND UNWATCHED"#)
    #expect(!RuleField.all.contains { $0.key == "watched" } && RuleField.retired.map(\.key) == ["watched"])
    #expect(RuleField.keywords["WATCHED"] == nil && RuleField.keywords["UNPLAYED"] == nil)
}

@Test func newSavesRefuseRetiredFiltersAndDateWatchedSort() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let heat = try itemID(db, "m1")
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/rules/fields", method: .get) { response in
            let fields = try decode(RuleFieldList.self, response)
            #expect(!fields.fields.contains { $0.key == "watched" } && fields.retired.map(\.key) == ["watched"])
        }
        var draft = CollectionDraft(title: "Unseen")
        draft.rule = SmartRule(expr: "MOVIE AND UNWATCHED")
        try await client.execute(uri: "/api/collections", method: .post, body: try json(draft)) { response in
            #expect(response.status == .badRequest)
        }
        draft.rule = nil
        draft.entries = [.init(kind: .movie, refID: heat)]
        draft.sortBy = .watched
        try await client.execute(uri: "/api/collections", method: .post, body: try json(draft)) { response in
            #expect(response.status == .badRequest)
            #expect(String(buffer: response.body).contains("Date Watched"))
        }
        let rule = SmartRule(rows: [RuleRow(field: "watched", op: "is", value: .bool(true))])
        let channel = ChannelDraft(name: "Seen", entries: [ChannelEntry(kind: .rule, refID: 0, rule: rule)])
        try await client.execute(uri: "/api/channels", method: .post, body: try json(channel)) { response in
            #expect(response.status == .badRequest)
        }
        // Previews flag the rule and match nothing.
        let preview = RulePreviewRequest(rule: SmartRule(match: .any, rows: [RuleRow(field: "genre", op: "any", value: .list(["Crime"])),
                                                                           RuleRow(field: "watched", op: "is", value: .bool(true))]),
                                         types: [.movie], limit: nil)
        try await client.execute(uri: "/api/rules/preview", method: .post, body: try json(preview)) { response in
            let result = try decode(RulePreview.self, response)
            #expect(result.retired && result.error != nil && result.count == 0)
            #expect(result.expression == #"GENRE "Crime" OR WATCHED"#)
        }
    }
}

@Test func upgradeKeepsLastResolvedOrderThroughSyncRestartAndUnrelatedEdits() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let heat = try itemID(db, "m1"), root = try itemID(db, "vr"), two = try itemID(db, "v2"), ten = try itemID(db, "v10")
    let one = try itemID(db, "v1")

    // A tester's schema-10 install with a Date Watched collection and a channel rule that nests UNWATCHED.
    try rewindToBeforeRetirement(db)
    let collections = CollectionStore(db: db)
    var shelf = CollectionDraft(title: "Recently watched")
    shelf.entries = [.init(kind: .movie, refID: heat), .init(kind: .video, refID: root), .init(kind: .video, refID: two)]
    shelf.sortBy = .alpha
    let collection = try collections.create(shelf, now: isoNow())
    try db.run("UPDATE collections SET sort_by = 'watched' WHERE id = ?", collection)
    let legacyRule = SmartRule(expr: #"VIDEO AND NOT (FOLDER "Extras" OR UNWATCHED)"#)
    let channels = ChannelStore(db: db)
    let channel = try channels.create(ChannelDraft(name: "Rewatch", entries: [
        ChannelEntry(kind: .rule, refID: 0, rule: SmartRule(expr: "VIDEO"), ruleTypes: [.video]),
        .init(kind: .primeCollection, refID: collection),
    ]), now: isoNow())
    try db.run("UPDATE channel_entries SET rule = ? WHERE channel_id = ? AND kind = 'rule'", try ruleJSON(legacyRule), channel)
    try db.run("UPDATE items SET played = 1 WHERE id IN (?, ?, ?)", ten, two, one)
    try db.run("UPDATE items SET last_played = '2026-11-30T20:00:00Z' WHERE id = ?", root)
    try db.run("UPDATE items SET last_played = '2026-11-01T20:00:00Z' WHERE id = ?", heat)

    try db.migrate()
    #expect(db.schemaVersion == migrations.count)
    #expect(try db.query("SELECT value FROM settings WHERE key = 'retiredRuleCapture'").isEmpty)
    let captured = try db.query("SELECT scope, captured_at, original, result FROM retired_rule_results ORDER BY scope")
    #expect(captured.map { $0.string("scope") } == ["collection", "rule"])
    #expect(captured[0].string("original")?.contains(#""sortBy":"watched""#) == true)

    // Date Watched kept its order, newest first; the rule kept its watched, non-Extras videos.
    let savedDraft = try #require(try collections.draft(id: collection))
    #expect(savedDraft.legacy?.snapshot?.itemIDs == [root, heat, two])
    let ruleEntry = try #require(try channels.entries(channelID: channel).first)
    #expect(try RetiredRules.ruleEntry(ruleEntry, db: db).snapshot?.itemIDs.sorted() == [two, ten].sorted())

    try await services.playout.rebuild(channelID: channel)
    let now = Int(clock.now.timeIntervalSince1970)
    let before = try airings(db, channel: channel, from: now)
    let hash = try db.query("SELECT program_hash FROM channels WHERE id = ?", channel).first?.string("program_hash")
    #expect(!before.isEmpty)

    // A full sync replaces the watch data (and a later account would too); the saved order doesn't move.
    await services.sync.runFull(trigger: "after upgrade")
    #expect(try db.query("SELECT id FROM items WHERE played = 1 OR last_played IS NOT NULL").isEmpty)
    #expect(try collections.draft(id: collection)?.legacy?.snapshot?.itemIDs == [root, heat, two])
    let index = try RuleIndex.load(db)
    #expect(collections.play(try #require(try collections.draft(id: collection)), index: index).itemIDs == [root, heat, two])

    // Restart: migrations again and a new playout service. Nothing is recaptured or rebuilt.
    try db.migrate()
    #expect(try db.query("SELECT captured_at FROM retired_rule_results ORDER BY scope").map { $0.string("captured_at") }
        == captured.map { $0.string("captured_at") })
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let restarted = PlayoutService(db: db, calendar: calendar, now: { clock.now })
    try await restarted.refreshAll()
    #expect(try airings(db, channel: channel, from: now) == before)
    #expect(try db.query("SELECT program_hash FROM channels WHERE id = ?", channel).first?.string("program_hash") == hash)

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        var draft = savedDraft
        // Readback flags.
        try await client.execute(uri: "/api/collections/\(collection)", method: .get) { response in
            let detail = try decode(CollectionDetail.self, response)
            #expect(detail.retired?.state == "retained" && detail.retired?.reasons == [RetiredRules.dateWatchedSort])
            #expect(detail.summary.repair == "retained" && detail.plays.map(\.itemID) == [root, heat, two])
            #expect(detail.draft.sortBy == .watched) // the original configuration is unchanged
            #expect(detail.sortError == detail.retired?.message && detail.ruleError == nil)
        }
        try await client.execute(uri: "/api/channels/\(channel)", method: .get) { response in
            let detail = try decode(ChannelDetail.self, response)
            #expect(detail.entries.map { $0.retired?.state } == ["retained", "retained"])
            #expect(detail.entries.first?.playableCount == 2)
            #expect(detail.entries.first?.ruleError?.contains("Watched filter") == true && detail.entries.last?.ruleError == nil)
        }

        // An unchanged retired channel rule can be saved with other edits; a new one can't.
        var channelDraft = try #require(try channels.draft(id: channel))
        channelDraft.name = "Rewatch Classics"
        try await client.execute(uri: "/api/channels/\(channel)", method: .put, body: try json(channelDraft)) { response in
            #expect(response.status == .ok)
        }
        #expect(try airings(db, channel: channel, from: now) == before)
        channelDraft.entries[0].rule = SmartRule(expr: #"VIDEO AND WATCHED"#)
        try await client.execute(uri: "/api/channels/\(channel)", method: .put, body: try json(channelDraft)) { response in
            #expect(response.status == .badRequest)
        }

        // Renaming keeps the saved order; changing the items or order while the retired sort stays is refused.
        draft.title = "Recently watched (old)"
        try await client.execute(uri: "/api/collections/\(collection)", method: .put, body: try json(draft)) { response in
            #expect(response.status == .ok)
            let detail = try decode(CollectionDetail.self, response)
            #expect(detail.retired?.state == "retained")
        }
        var changed = draft
        changed.entries.removeLast()
        try await client.execute(uri: "/api/collections/\(collection)", method: .put, body: try json(changed)) { response in
            #expect(response.status == .badRequest)
        }

        // A supported replacement clears the flag and the saved result.
        draft.sortBy = .added
        try await client.execute(uri: "/api/collections/\(collection)", method: .put, body: try json(draft)) { response in
            #expect(response.status == .ok)
            let detail = try decode(CollectionDetail.self, response)
            #expect(detail.retired == nil)
        }
        #expect(try db.query("SELECT key FROM retired_rule_results WHERE scope = 'collection'").isEmpty)
    }
}

@Test func retiredSettingsWithoutASavedResultNeedRepairAndKeepCommittedAirings() async throws {
    let (db, _, services, clock) = try await playoutFixture()
    let heat = try itemID(db, "m1"), root = try itemID(db, "vr")
    let channels = ChannelStore(db: db)
    let collections = CollectionStore(db: db)

    // Unknown personal data at the upgrade captures nothing.
    try rewindToBeforeRetirement(db)
    var shelf = CollectionDraft(title: "Watched recently")
    shelf.entries = [.init(kind: .movie, refID: heat), .init(kind: .video, refID: root)]
    let collection = try collections.create(shelf, now: isoNow())
    try db.run("UPDATE collections SET sort_by = 'watched' WHERE id = ?", collection)
    try db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('jellyfinPersonalDataScope', 'none')")
    try db.migrate()
    let row = try #require(try db.query("SELECT result FROM retired_rule_results WHERE scope = 'collection'").first)
    #expect(row.string("result") == nil)
    let legacy = try #require(try collections.draft(id: collection)?.legacy)
    #expect(legacy.reasons == [RetiredRules.dateWatchedSort] && legacy.snapshot == nil && legacy.capturedAt != nil)
    #expect(collections.play(try #require(try collections.draft(id: collection)), index: try RuleIndex.load(db)).itemIDs.isEmpty)

    // A channel with committed airings whose rule turns out to be retired, with nothing saved for it.
    let rule = SmartRule(rows: [RuleRow(field: "folder", op: "any", value: .list(["Course"]))])
    let channel = try channels.create(ChannelDraft(name: "Lectures", entries: [ChannelEntry(kind: .rule, refID: 0, rule: rule, ruleTypes: [.video])]),
                                      now: isoNow())
    try await services.playout.rebuild(channelID: channel)
    let now = Int(clock.now.timeIntervalSince1970)
    let before = try airings(db, channel: channel, from: now)
    #expect(!before.isEmpty)
    let partial = SmartRule(expr: #"FOLDER "Course" AND UNWATCHED"#)
    try db.run("UPDATE channel_entries SET rule = ? WHERE channel_id = ?", try ruleJSON(partial), channel)

    // FOLDER "Course" alone would match three videos; the retired rule is never evaluated in part.
    let entries = try channels.entries(channelID: channel)
    #expect(try ProgramList.expand(entries, db: db).isEmpty)
    try await services.playout.refresh(channelID: channel)
    try await services.playout.rebuild(channelID: channel)
    try await services.playout.refreshAll()
    clock.advance(86_400)
    try await services.playout.refresh(channelID: channel)
    #expect(try airings(db, channel: channel, from: now) == before)

    let info = try channels.describe(try #require(entries.first))
    #expect(info.retired?.state == "needsRepair" && info.retired?.reasons == [RetiredRules.watchedFilter])
    #expect(info.retired?.message.contains("Choose a replacement") == true)
    #expect(try collections.detail(id: collection, index: try RuleIndex.load(db))?.retired?.state == "needsRepair")

    // Saving the channel unchanged keeps the airings; a supported replacement rebuilds after the current airing.
    let saved = try #require(try channels.draft(id: channel))
    try await services.playout.saveChannel(id: channel, draft: saved, updatedAt: isoNow())
    #expect(try airings(db, channel: channel, from: now) == before)
    var repaired = saved
    repaired.entries = [ChannelEntry(kind: .rule, refID: 0, rule: rule, ruleTypes: [.video])]
    try await services.playout.saveChannel(id: channel, draft: repaired, updatedAt: isoNow())
    try await services.playout.refresh(channelID: channel)
    let horizon = try db.query("SELECT MAX(end) AS e FROM airings WHERE channel_id = ?", channel).first?.int("e") ?? 0
    #expect(horizon >= Int(clock.now.timeIntervalSince1970) + PlayoutBuilder.horizon)
    #expect(try channels.describe(try #require(try channels.entries(channelID: channel).first)).retired == nil)
}
