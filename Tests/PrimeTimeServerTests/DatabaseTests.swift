import Foundation
import Testing
@testable import PrimeTimeServer

@Test func migrationsApplyOnceAndRecordVersions() throws {
    let path = FileManager.default.temporaryDirectory.appendingPathComponent("primetime-\(UUID().uuidString).sqlite").path
    defer { try? FileManager.default.removeItem(atPath: path) }
    let db = try Database(path: path)
    try db.migrate()
    #expect(db.schemaVersion == migrations.count)
    // Reopening and migrating again changes nothing.
    let reopened = try Database(path: path)
    try reopened.migrate()
    #expect(try reopened.query("SELECT COUNT(*) AS n FROM schema_migrations").first?.int("n") == migrations.count)
    // A newly appended migration runs on its own.
    try reopened.migrate(migrations + ["CREATE TABLE extra (id INTEGER PRIMARY KEY)"])
    #expect(reopened.schemaVersion == migrations.count + 1)
}

@Test func bindingRowsAndTransactions() throws {
    let db = try Database(path: ":memory:")
    try db.execute("CREATE TABLE t (i INTEGER, r REAL, s TEXT, b INTEGER, n TEXT)")
    let nothing: String? = nil
    try db.run("INSERT INTO t VALUES (?, ?, ?, ?, ?)", 42, 1.5, "it's", true, nothing)
    let row = try #require(try db.query("SELECT * FROM t").first)
    #expect(row.int("i") == 42)
    #expect(row.double("r") == 1.5)
    #expect(row.string("s") == "it's")
    #expect(row.bool("b") == true)
    #expect(row["n"] == .null)

    #expect(throws: SQLiteError.self) {
        try db.transaction {
            try db.run("INSERT INTO t (i) VALUES (1)")
            try db.run("INSERT INTO missing_table VALUES (1)")
        }
    }
    #expect(try db.query("SELECT COUNT(*) AS n FROM t").first?.int("n") == 1)
    #expect(try db.run("UPDATE t SET i = 7") == 1)
}

@Test func jsonFunctionsAreAvailable() throws {
    let db = try Database(path: ":memory:")
    let rows = try db.query("SELECT value FROM json_each(?)", #"["Drama","Comedy"]"#)
    #expect(rows.compactMap { $0.string("value") } == ["Drama", "Comedy"])
}

@Test func concurrentInsertReturnsItsOwnRowID() async throws {
    let db = try testDatabase()
    try db.execute("CREATE TABLE insert_probe (id INTEGER PRIMARY KEY, name TEXT)")
    try await withThrowingTaskGroup(of: Void.self) { group in
        for n in 0..<100 {
            group.addTask {
                let name = "row-\(n)"
                let id = try db.insert("INSERT INTO insert_probe (name) VALUES (?)", name)
                #expect(try db.query("SELECT name FROM insert_probe WHERE id = ?", id).first?.string("name") == name)
            }
        }
        try await group.waitForAll()
    }
}

@Test func creatorChannelUpgradePreservesFallbackScheduleAndGuideIdentity() throws {
    let db = try Database(path: ":memory:")
    try db.migrate(Array(migrations.prefix(11)))
    #expect(db.schemaVersion == 11)
    try db.run("""
        INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
        VALUES (1, 'movie-1', 'movie', 'Fallback Movie', 'fallback movie', 'fixture', 600000000)
        """)
    let store = ChannelStore(db: db)
    let group = try store.createGroup(name: "Favorites")
    let id = try store.create(ChannelDraft(name: "Creator Channel", number: 42, logoURL: "https://images.example/logo.png",
                                          favorite: true, groupIDs: [group.id], entries: [.init(kind: .movie, refID: 1)]),
                              now: "fixture")
    try db.run("UPDATE channels SET live_url = ?, live_platform = 'twitch', live_quality = '720p' WHERE id = ?",
               "https://www.twitch.tv/creator", id)
    try db.run("INSERT INTO settings (key, value) VALUES ('liveEnabled', 'true')")
    try db.run("INSERT INTO youtube_quota (day, used) VALUES ('2026-12-10', 1)")
    try db.run("""
        INSERT INTO airings (id, channel_id, start, end, item_id, seq_index, airing_kind, in_point, out_point, loop)
        VALUES (7, ?, 100, 110, 1, 0, 'fallback', 30, 40, 1)
        """, id)
    let channel = try #require(try store.summary(id: id))
    let draft = try #require(try store.draft(id: id))
    let guide = GuideQueries(db: db)
    let airings = try guide.airings(channelIDs: [id], from: 100, to: 110)
    #expect(airings[id]?.map(\.id) == [7])

    try db.migrate()
    #expect(db.schemaVersion == 12)
    try db.run("UPDATE schema_migrations SET applied_at = 'recorded' WHERE version = 12")
    try db.migrate()

    let row = try #require(try db.query("SELECT live_url, live_platform, live_quality FROM channels WHERE id = ?", id).first)
    #expect(row["live_url"] == .null && row["live_platform"] == .null && row.string("live_quality") == "best")
    #expect(try db.query("SELECT value FROM settings WHERE key = 'liveEnabled'").isEmpty)
    #expect(try db.query("SELECT name FROM sqlite_master WHERE name = 'youtube_quota'").isEmpty)
    #expect(try db.query("SELECT applied_at FROM schema_migrations WHERE version = 12").map { $0.string("applied_at") } == ["recorded"])
    #expect(try store.summary(id: id) == channel)
    #expect(try store.draft(id: id) == draft)
    #expect(try guide.airings(channelIDs: [id], from: 100, to: 110) == airings)
    let now = try guide.now(channel: channel, at: Date(timeIntervalSince1970: 105))
    #expect(now.current?.title == "Fallback Movie" && now.current?.inPoint == 30 && now.current?.loop == true)
    let xml = XMLTV.render(.init(from: Date(timeIntervalSince1970: 100), to: Date(timeIntervalSince1970: 110),
                                 totalChannels: 1, channels: [.init(channel: channel, airings: airings[id] ?? [])]), baseURL: nil)
    #expect(xml.contains("channel id=\"primetime.\(id)\"") && xml.contains("Fallback Movie"))
}
