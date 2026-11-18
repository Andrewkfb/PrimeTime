import Foundation
#if os(Linux)
import Glibc
#else
import Darwin
#endif
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private func scratch() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("hardening-\(UUID())")
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

@Test func backupRoundTripPreservesProgrammingAndArtwork() async throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let (db, provider, services, clock) = try await playoutFixture()
    let movie = try itemID(db, "m1")
    let id = try ChannelStore(db: db).create(ChannelDraft(name: "Backup", entries: [.init(kind: .movie, refID: movie)]), now: isoNow())
    try db.run("INSERT INTO channel_groups (id, name) VALUES (1, 'Movies')")
    try db.run("INSERT INTO channel_group_members VALUES (?, 1)", id)
    var collection = CollectionDraft(title: "Smart")
    collection.rule = SmartRule(expr: "MOVIE")
    collection.entries = [.init(kind: .movie, refID: movie)]
    let collectionID = try CollectionStore(db: db).create(collection, now: isoNow())
    try db.run("INSERT INTO collection_publications (collection_id, marker, enabled, server_id, remote_id) VALUES (?, 'backup-owned', 1, 'fixture-server', 'fixture-mirror')", collectionID)
    let nestedID = try #require(try db.query("SELECT id FROM video_groups WHERE name = 'Extras'").first?.int("id"))
    try db.run("UPDATE video_groups SET numbered_course = 1, favorite = 1 WHERE id = ?", nestedID)
    try db.run("UPDATE collections SET image_file = 'test.png' WHERE id = ?", collectionID)
    var programming = ChannelProgramming(); programming.mode = .programmed
    var slot = ProgramSlot(); slot.id = "saved-slot"; slot.startMinute = 0
    slot.entry = .init(kind: .primeCollection, refID: collectionID)
    programming.templates = [DayTemplate(id: "saved-day", slots: [slot])]
    programming.overrides = [DatedOverride(date: "2027-01-16", template: DayTemplate(id: "copied", name: "Backup special", slots: [slot]))]
    let programmed = try ChannelStore(db: db).create(ChannelDraft(name: "Programmed", entries: [.init(kind: .rule, refID: 0, rule: SmartRule(expr: "MOVIE")), .init(kind: .primeCollection, refID: collectionID)], programming: programming), now: isoNow())
    try db.run("INSERT INTO settings VALUES ('test', 'saved')")
    try db.run("UPDATE channels SET logo_file = 'test.png' WHERE id = ?", id)
    for folder in ["logos", "images"] {
        try FileManager.default.createDirectory(at: root.appendingPathComponent(folder), withIntermediateDirectories: true)
        try Data([137, 80, 78, 71]).write(to: root.appendingPathComponent("\(folder)/test.png"))
    }
    try Data("secret".utf8).write(to: root.appendingPathComponent("server.env"))
    try await services.playout.refreshAll()
    let original = try GuideQueries(db: db, provider: provider).airings(channelIDs: [id], from: Int(clock.now.timeIntervalSince1970), to: Int(clock.now.timeIntervalSince1970) + 86400)
    let backup = try Backups.export(db: db, directory: root.path)
    let decoded = try JSONDecoder().decode(BackupArchive.self, from: backup)
    #expect(decoded.files.count == 3)
    #expect(!String(decoding: backup, as: UTF8.self).contains("secret"))
    let target = root.appendingPathComponent("restored")
    try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)
    try Data("previous".utf8).write(to: target.appendingPathComponent("primetime.sqlite"))
    let previous = try Backups.restore(backup, directory: target.path)
    #expect(try String(contentsOfFile: previous + "/primetime.sqlite", encoding: .utf8) == "previous")
    let restored = try Database(path: target.appendingPathComponent("primetime.sqlite").path)
    #expect(restored.schemaVersion == migrations.count)
    #expect(try restored.query("PRAGMA foreign_key_check").isEmpty)
    #expect(try CollectionStore(db: restored).draft(id: collectionID)?.rule == collection.rule)
    #expect(try ChannelStore(db: restored).draft(id: programmed)?.programming == programming)
    #expect(try ChannelStore(db: restored).draft(id: programmed)?.entries.first?.rule == SmartRule(expr: "MOVIE"))
    #expect(try restored.query("SELECT value FROM settings WHERE key = 'test'").first?.string("value") == "saved")
    #expect(try restored.query("SELECT COUNT(*) AS n FROM channel_group_members").first?.int("n") == 1)
    #expect(try restored.query("SELECT marker FROM collection_publications WHERE collection_id = ?", collectionID).first?.string("marker") == "backup-owned")
    let nested = try #require(try restored.query("SELECT * FROM video_groups WHERE id = ?", nestedID).first)
    #expect(nested.int("parent_id") != nil && nested.int("root_id") != nil)
    #expect(nested.bool("numbered_course") == true && nested.bool("favorite") == true)
    let playout = PlayoutService(db: restored, now: { clock.now })
    let reconnect = AppServices(provider: provider, db: restored, playout: playout)
    await reconnect.sync.runFull(trigger: "test")
    let guide = try GuideQueries(db: restored, provider: provider).airings(channelIDs: [id], from: Int(clock.now.timeIntervalSince1970), to: Int(clock.now.timeIntervalSince1970) + 86400)
    #expect(guide[id]?.map(\.itemID) == original[id]?.map(\.itemID))
    let programmedGuide = try GuideQueries(db: restored, provider: provider).airings(channelIDs: [programmed], from: Int(clock.now.timeIntervalSince1970), to: Int(clock.now.timeIntervalSince1970) + 86400)
    #expect(programmedGuide[programmed]?.isEmpty == false)
    #expect(try Data(contentsOf: target.appendingPathComponent("images/test.png")) == Data([137, 80, 78, 71]))
}

@Test func backupRejectsCorruptionPathsNewerSchemasAndRunningServer() throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let db = try Database(path: ":memory:"); try db.migrate()
    let data = try Backups.export(db: db, directory: root.path)
    var archive = try JSONDecoder().decode(BackupArchive.self, from: data)
    archive.files[0].crc32 = "bad"
    #expect(throws: ConfigurationError.self) { try Backups.restore(JSONEncoder().encode(archive), directory: root.path) }
    archive = try JSONDecoder().decode(BackupArchive.self, from: data)
    archive.files.append(.init(path: "../escape", data: Data()))
    #expect(throws: ConfigurationError.self) { try Backups.restore(JSONEncoder().encode(archive), directory: root.path) }
    archive = try JSONDecoder().decode(BackupArchive.self, from: data); archive.schemaVersion += 1
    #expect(throws: ConfigurationError.self) { try Backups.restore(JSONEncoder().encode(archive), directory: root.path) }
    let lock = try ConfigLock(directory: root.path)
    #expect(throws: ConfigurationError.self) { try ConfigLock(directory: root.path) }
    withExtendedLifetime(lock) {}
    #expect(checksum(Data("123456789".utf8)) == "cbf43926")
}

@Test func interruptedRestoreRecoversMovedAndNotYetMovedFiles() throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let previous = root.appendingPathComponent("restore-previous-test")
    try FileManager.default.createDirectory(at: previous, withIntermediateDirectories: true)
    try Data("old".utf8).write(to: previous.appendingPathComponent("primetime.sqlite"))
    try Data("new".utf8).write(to: root.appendingPathComponent("primetime.sqlite"))
    try FileManager.default.createDirectory(at: root.appendingPathComponent("logos"), withIntermediateDirectories: true)
    try Data("untouched".utf8).write(to: root.appendingPathComponent("logos/test"))
    try Data(#"{"previous":"restore-previous-test","existed":["primetime.sqlite","logos"]}"#.utf8).write(to: root.appendingPathComponent(".restore-in-progress.json"))
    try Backups.recoverInterruptedRestore(directory: root.path)
    #expect(try String(contentsOf: root.appendingPathComponent("primetime.sqlite"), encoding: .utf8) == "old")
    #expect(try String(contentsOf: root.appendingPathComponent("logos/test"), encoding: .utf8) == "untouched")
}

@Test(arguments: 1..<migrations.count) func everyPopulatedSchemaUpgrades(version: Int) throws {
    let db = try Database(path: ":memory:"); try db.migrate(Array(migrations.prefix(version)))
    try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) VALUES (1, 'id', 'movie', 'Saved', 'Saved', 'now')")
    try db.run("INSERT INTO settings VALUES ('saved', 'value')")
    if version >= 2 {
        try db.run("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (1, 1, 'Saved', 'now', 'now')")
        try db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id) VALUES (1, 0, 'movie', 1)")
        try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (1, 100, 200, 1, 0)")
    }
    if version >= 3 { try db.run("INSERT INTO collections (id, title, rule, created_at, updated_at) VALUES (1, 'Saved', 'MOVIE', 'now', 'now')") }
    if version >= 5 { try db.run("UPDATE channels SET programming = ?", #"{"mode":"programmed","templates":[]}"#) }
    try db.migrate()
    #expect(db.schemaVersion == migrations.count)
    #expect(try db.query("PRAGMA foreign_key_check").isEmpty)
    #expect(try db.query("SELECT title FROM items").first?.string("title") == "Saved")
    if version >= 2 { #expect(try db.query("SELECT item_id FROM airings").first?.int("item_id") == 1) }
    if version >= 3 { #expect(try db.query("SELECT rule FROM collections").first?.string("rule") == "MOVIE") }
    if version >= 5 { #expect(try db.query("SELECT programming FROM channels").first?.string("programming") == #"{"mode":"programmed","templates":[]}"#) }
}

@Test func playbackCredentialMustBeSeparateAndVerifiedNonAdmin() async throws {
    #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: "http://nas", apiKey: "admin", playbackToken: "admin") }
    for (policy, accepted) in [("false", true), ("true", false)] {
        let client = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://nas", apiKey: "admin", userID: "viewer", playbackToken: "viewer-token")) { request in
            #expect(request.value(forHTTPHeaderField: "Authorization") == "MediaBrowser Token=\"viewer-token\"")
            #expect(request.url?.path == "/Users/Me")
            return HTTPResult(status: 200, data: Data("{\"Id\":\"viewer\",\"Policy\":{\"IsAdministrator\":\(policy),\"EnableMediaPlayback\":true}}".utf8))
        }
        #expect(client.streamURL(itemID: "id") == nil)
        await client.validatePlaybackCredential()
        #expect((client.streamURL(itemID: "id") != nil) == accepted)
        #expect(client.streamURL(itemID: "id")?.absoluteString.contains("admin") != true)
    }
}

@Test func playbackCredentialRecoversAfterTransientValidationFailure() async throws {
    actor Responses {
        var status = 200
        func set(_ value: Int) { status = value }
        func response() -> HTTPResult {
            HTTPResult(status: status, data: Data(#"{"Id":"viewer","Policy":{"IsAdministrator":false,"EnableMediaPlayback":true}}"#.utf8))
        }
    }
    let responses = Responses()
    let client = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://fixture.invalid", apiKey: "fixture-admin", userID: "viewer", playbackToken: "fixture-viewer")) { _ in await responses.response() }
    #expect(client.streamURL(itemID: "movie") == nil)
    await client.validatePlaybackCredential()
    #expect(client.streamURL(itemID: "movie") != nil)
    await responses.set(503)
    await client.validatePlaybackCredential()
    #expect(client.streamURL(itemID: "movie") == nil)
    await responses.set(200)
    await client.validatePlaybackCredential()
    #expect(client.streamURL(itemID: "movie") != nil)
}

@Test func batchUndoUsesFreshMetadataAndProtectsLaterChanges() async throws {
    let (db, provider, services, _) = try await playoutFixture()
    let id = try itemID(db, "m1")
    try await provider.editItem(itemID: "m1", edits: [.init(field: .tags, op: "set", values: ["fresh"] )])
    let item = BatchItem(id: id, title: "Heat", kind: "movie", before: [:], after: [:], changed: true)
    let result = try await services.batchEditor.apply([(item, "m1")], edits: [.init(field: .tags, op: "set", values: ["new"])], provider: provider)
    #expect(result.items.first?.before["tags"] == ["fresh"])
    let batch = try #require(result.batchID)
    try await provider.editItem(itemID: "m1", edits: [.init(field: .tags, op: "set", values: ["later"])])
    let conflict = try await services.batchEditor.revert(batch, provider: provider)
    #expect(conflict.failed == 1)
    #expect(try await provider.items(ids: ["m1"]).first?.tags == ["later"])
    try await provider.editItem(itemID: "m1", edits: [.init(field: .tags, op: "set", values: ["new"])])
    let restored = try await services.batchEditor.revert(batch, provider: provider)
    #expect(restored.changed == 1)
    #expect(try await provider.items(ids: ["m1"]).first?.tags == ["fresh"])
}

@Test func quotaPersistsAndResetsAtPacificMidnight() throws {
    let db = try Database(path: ":memory:"); try db.migrate()
    let budget = YouTubeBudget(db: db)
    let before = ISO8601DateFormatter().date(from: "2026-10-24T06:59:59Z")!
    try budget.reserve(at: before)
    #expect(try YouTubeBudget(db: db).used(at: before) == 1)
    #expect(try budget.used(at: before.addingTimeInterval(1)) == 0)
    try db.run("UPDATE youtube_quota SET used = ?", YouTubeBudget.limit)
    #expect(throws: LiveError.self) { try budget.reserve(at: before) }
}

@Test func operationLogsRotateWithinBudget() throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let log = OperationLog(directory: root.path, maxBytes: 100, generations: 2)
    for _ in 0..<30 { log.record(.sync, outcome: .succeeded) }
    let files = try FileManager.default.contentsOfDirectory(at: root.appendingPathComponent("logs"), includingPropertiesForKeys: nil)
    #expect(files.count == 3)
    #expect(log.isWritable)
}

@Test func operationLogsAreReadableNewestFirstAcrossGenerations() async throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let db = try Database(path: ":memory:"); try db.migrate()
    let channel = try ChannelStore(db: db).create(ChannelDraft(name: "Creator"), now: isoNow())
    let log = OperationLog(directory: root.path, maxBytes: 200, generations: 2)
    log.record(.startup, outcome: .started)
    for _ in 0..<5 { log.record(.sync, outcome: .succeeded) }
    log.record(.live, outcome: .live, id: channel)
    log.record(.playback, outcome: .failed, id: 999)
    let recent = log.recent(limit: 100)
    #expect(recent.first?.event == "playback" && recent.dropFirst().first?.event == "live")
    #expect(log.recent(limit: 3).count == 3)
    let services = AppServices(provider: nil, db: db, configDirectory: root.path, log: log)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/system/logs?limit=2", method: .get) { response in
            #expect(response.status == .ok)
            let page = try JSONDecoder().decode(OperationLogPage.self, from: Data(response.body.readableBytesView))
            #expect(page.available && page.entries.count == 2)
            #expect(page.entries[0].event == "playback" && page.entries[0].id == 999 && page.entries[0].subject == nil)
            #expect(page.entries[1].subject == "Creator")
        }
        try await client.execute(uri: "/api/system/logs/download", method: .get) { response in
            #expect(response.status == .ok)
            #expect(response.headers[.contentDisposition]?.contains("primetime-operations.jsonl") == true)
            let lines = String(decoding: Data(response.body.readableBytesView), as: UTF8.self).split(separator: "\n")
            #expect(lines.count == recent.count)
            #expect(lines.last?.contains("playback") == true)
        }
    }
    let unlogged = AppServices(provider: nil, db: db, configDirectory: root.path)
    try await Application(router: makeRouter(services: unlogged)).test(.router) { client in
        try await client.execute(uri: "/api/system/logs", method: .get) { response in
            let page = try JSONDecoder().decode(OperationLogPage.self, from: Data(response.body.readableBytesView))
            #expect(!page.available && page.entries.isEmpty)
        }
    }
}

@Test func playoutGoldenAcrossPlatformsAndDST() throws {
    var calendar = Calendar(identifier: .gregorian); calendar.timeZone = TimeZone(identifier: "America/New_York")!
    let programs = (1...9).map { ProgramCandidate(itemID: $0, duration: 3600 + $0 * 17, showKey: "item:\($0)", season: nil, episode: nil, release: "2000") }
    let builder = PlayoutBuilder(channelID: 7, mode: .random, programs: programs, calendar: calendar)
    let start = Int(calendar.date(from: DateComponents(year: 2026, month: 11, day: 1, hour: 0))!.timeIntervalSince1970)
    let rows = builder.build(from: start, until: start + 3 * 86400, resume: nil)
    let text = rows.map { "\($0.start),\($0.end),\($0.itemID),\($0.seqIndex),\($0.seqDay ?? "")" }.joined(separator: "\n") + "\n"
    let fixture = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Contracts/playout-golden.txt")
    if ProcessInfo.processInfo.environment["PRIMETIME_UPDATE_CONTRACTS"] == "1" { try text.write(to: fixture, atomically: true, encoding: .utf8) }
    #expect(try String(contentsOf: fixture, encoding: .utf8) == text)
}

@Test func fiftyChannelPerformanceMeasurement() async throws {
    let base = ProcessInfo.processInfo.environment["PRIMETIME_PERFORMANCE_DIR"] ?? NSTemporaryDirectory()
    let directory = URL(fileURLWithPath: base).appendingPathComponent("primetime-performance-\(UUID())")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let db = try Database(path: directory.appendingPathComponent("test.sqlite").path); try db.migrate()
    for id in 1...40 {
        try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks) VALUES (?, ?, 'movie', 'Movie', 'Movie', 'now', ?)", id, "movie\(id)", (1200 + id * 30) * 10_000_000)
    }
    let entries = (1...40).map { ChannelEntry(kind: .movie, refID: $0) }
    var channels: [Int] = []
    for number in 1...50 {
        var draft = ChannelDraft(name: "Channel \(number)", number: number, orderMode: .random, entries: entries)
        if number > 25 { draft.programming.mode = .programmed }
        channels.append(try ChannelStore(db: db).create(draft, now: isoNow()))
    }
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    let playout = PlayoutService(db: db, now: { now })
    let start = Date(); try await playout.refreshAll(); let buildSeconds = Date().timeIntervalSince(start)
    let guideStart = Date()
    let guide = try GuideQueries(db: db, provider: nil).airings(channelIDs: channels, from: 1_800_000_000, to: 1_800_086_400, merged: true)
    let bytes = try JSONEncoder().encode(guide).count
    let guideSeconds = Date().timeIntervalSince(guideStart)
    var usage = rusage()
    #if os(Linux)
    let memoryStatus = getrusage(Int32(RUSAGE_SELF.rawValue), &usage)
    let peakRSSBytes = Int64(usage.ru_maxrss) * 1024
    #else
    let memoryStatus = getrusage(RUSAGE_SELF, &usage)
    let peakRSSBytes = Int64(usage.ru_maxrss)
    #endif
    #expect(memoryStatus == 0 && peakRSSBytes > 0)
    #expect(guide.count == 50)
    #expect(try db.query("SELECT MIN(last) AS horizon FROM (SELECT MAX(end) AS last FROM airings GROUP BY channel_id)").first?.int("horizon") ?? 0 >= 1_800_000_000 + 7 * 86400)
    // NAS budgets are deliberately unset until measured; setting them makes the measurement a gate.
    if let limit = ProcessInfo.processInfo.environment["PRIMETIME_BUILD_BUDGET_SECONDS"].flatMap(Double.init) { #expect(buildSeconds <= limit) }
    if let limit = ProcessInfo.processInfo.environment["PRIMETIME_GUIDE_BUDGET_SECONDS"].flatMap(Double.init) { #expect(guideSeconds <= limit) }
    if let value = ProcessInfo.processInfo.environment["PRIMETIME_MEMORY_BUDGET_MB"] {
        let limit = try #require(Double(value), "PRIMETIME_MEMORY_BUDGET_MB must be a positive MiB value")
        #expect(limit.isFinite && limit > 0 && Double(peakRSSBytes) <= limit * 1024 * 1024)
    }
    print("PERFORMANCE: 50 channels (25 Simple, 25 Programmed) / 7 days build=\(buildSeconds)s; 24h guide=\(guideSeconds)s bytes=\(bytes); processPeakRSSBytes=\(peakRSSBytes)")
}

private actor QuotaFixture {
    var calls = 0
    func send(_ request: URLRequest) throws -> Data {
        let parts = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)!
        if request.url!.host == "www.youtube.com" {
            let channel = parts.queryItems!.first { $0.name == "channel_id" }!.value!
            let index = Int(channel.suffix(2))!
            // A normal catalogue plus one live stream for each of 50 creators.
            let ids = (0..<15).map { String(format: "%02d%09d", index, $0) }
            return Data(("<feed xmlns:yt=\"http://www.youtube.com/xml/schemas/2015\">" + ids.map { "<entry><yt:videoId>\($0)</yt:videoId></entry>" }.joined() + "</feed>").utf8)
        }
        calls += 1
        let ids = parts.queryItems!.first { $0.name == "id" }!.value!.split(separator: ",").map(String.init)
        #expect(ids.count <= 50)
        let items: [[String: Any]] = ids.map { id in
            let live = id.hasSuffix("000000000")
            return ["id": id, "snippet": ["title": "Test", "liveBroadcastContent": live ? "live" : "none"],
                    "liveStreamingDetails": live ? ["actualStartTime": "2026-10-24T00:00:00Z"] : [:]]
        }
        return try JSONSerialization.data(withJSONObject: ["items": items])
    }
}

@Test func fiftyCreatorsStayWithinDailyQuota() async throws {
    let fixture = QuotaFixture()
    let db = try Database(path: ":memory:"); try db.migrate()
    try SettingsStore(db: db).setLiveEnabled(true)
    let monitor = LiveMonitor(configuration: try LiveConfiguration(environment: ["YOUTUBE_API_KEY": "test"]), http: LiveHTTP(send: { try await fixture.send($0) }), db: db)
    let creators = try (0..<50).map { try LiveCreator(url: "UC12345678901234567890" + String(format: "%02d", $0)) }
    // Execute a full day of two-minute refreshes; avoid wall-clock sleeps between polling rounds.
    for _ in 0..<720 {
        await withTaskGroup(of: Void.self) { group in
            for (id, creator) in creators.enumerated() { group.addTask { await monitor.refresh(channelID: id, creator: creator) } }
        }
    }
    let calls = await fixture.calls
    #expect(calls >= 720 && calls < 2000)
    #expect(try YouTubeBudget(db: db).used() == calls)
    #expect(await monitor.status(channelID: 0, creator: creators[0]).state == "live")
}

@Test func operationalRoutesExportStateAndShowLowHorizons() async throws {
    let root = try scratch(); defer { try? FileManager.default.removeItem(at: root) }
    let db = try Database(path: ":memory:"); try db.migrate()
    _ = try ChannelStore(db: db).create(ChannelDraft(name: "No schedule"), now: isoNow())
    let services = AppServices(provider: nil, db: db, configDirectory: root.path, log: OperationLog(directory: root.path))
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/system/status", method: .get) { response in
            #expect(response.status == .ok)
            let status = try JSONDecoder().decode(SystemStatus.self, from: Data(response.body.readableBytesView))
            #expect(status.channels.first?.warning == true)
            #expect(status.playbackCredential == "not configured")
        }
        try await client.execute(uri: "/api/system/backup", method: .get) { response in
            #expect(response.status == .ok)
            #expect(response.headers[.cacheControl] == "no-store")
            let backup = try JSONDecoder().decode(BackupArchive.self, from: Data(response.body.readableBytesView))
            #expect(backup.schemaVersion == migrations.count)
        }
    }
}

@Test func artworkMutationsRemoveOnlyUnreferencedFilesAndBackupsKeepTheirCopy() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: root) }
    let db = try testDatabase()
    let channel = try db.transaction { try ChannelStore(db: db).create(ChannelDraft(name: "Artwork"), now: isoNow()) }
    let collection = try db.transaction { try CollectionStore(db: db).create(CollectionDraft(title: "Artwork"), now: isoNow()) }
    let services = AppServices(provider: nil, db: db, configDirectory: root.path)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        for (route, folder, table, column, id) in [
            ("channels/\(channel)/logo", "logos", "channels", "logo_file", channel),
            ("collections/\(collection)/image", "images", "collections", "image_file", collection),
        ] {
            var previous: String?
            for _ in 0..<2 {
                try await client.execute(uri: "/api/\(route)", method: .put, headers: [.contentType: "image/png"], body: ByteBuffer(bytes: [137,80,78,71])) { response in
                    #expect(response.status == .ok)
                }
                if let previous { #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("\(folder)/\(previous)").path)) }
                previous = try #require(try db.query("SELECT \(column) AS file FROM \(table) WHERE id = ?", id).first?.string("file"))
            }
            let archive = try JSONDecoder().decode(BackupArchive.self, from: Backups.export(db: db, directory: root.path))
            try await client.execute(uri: "/api/\(route)", method: .delete) { #expect($0.status == .ok) }
            #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("\(folder)/\(previous!)").path))
            #expect(archive.files.contains { $0.path == "\(folder)/\(previous!)" && $0.data == Data([137,80,78,71]) })
            try await client.execute(uri: "/api/\(route)", method: .put, headers: [.contentType: "image/png"], body: ByteBuffer(bytes: [137,80,78,71])) { #expect($0.status == .ok) }
            let file = try #require(try db.query("SELECT \(column) AS file FROM \(table) WHERE id = ?", id).first?.string("file"))
            try await client.execute(uri: "/api/\(table)/\(id)", method: .delete) { #expect([.ok, .noContent].contains($0.status)) }
            #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("\(folder)/\(file)").path))
        }
    }
    let outside = root.appendingPathComponent("keep.png")
    try Data([1]).write(to: outside)
    try Artwork.remove("../keep.png", folder: "logos", directory: root.path, db: db)
    #expect(FileManager.default.fileExists(atPath: outside.path))
}
