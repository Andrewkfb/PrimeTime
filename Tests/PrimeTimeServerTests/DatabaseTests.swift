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
