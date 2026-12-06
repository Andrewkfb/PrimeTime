import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func nestedMigrationPreservesReferencesCoursesAndSubtreePlayback() throws {
    let db = try Database(path: ":memory:")
    try db.migrate(Array(migrations.prefix(7)))
    try db.run("INSERT INTO libraries (id, provider_id, name, kind, locations) VALUES (1, 'videos', 'Videos', 'homevideos', '[\"/videos\"]')")
    try db.run("INSERT INTO video_groups (id, library_id, name, path, numbered_course, favorite) VALUES (42, 1, 'Course', '/videos/Course', 1, 1)")
    for (id, name) in [(1, "2 Intro.mp4"), (2, "Part_A/10 End.mp4"), (3, "Part_A/3 More.mp4"), (4, "PartXA/4 Other.mp4")] {
        try db.run("""
            INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, relative_path, group_order, runtime_ticks, problems, synced_at)
            VALUES (?, ?, 'video', 1, ?, ?, ?, 42, ?, ?, 600000000, '', 'fixture')
            """, id, "v\(id)", name, name, "/videos/Course/" + name, name, id)
    }
    try db.run("INSERT INTO video_groups (id, library_id, name, path) VALUES (43, 1, 'Loose Videos', '/videos')")
    try db.run("INSERT INTO items (id, provider_id, kind, library_id, title, sort_title, path, video_group_id, relative_path, group_order, runtime_ticks, synced_at) VALUES (5, 'v5', 'video', 1, 'Loose', 'loose', '/videos/Loose.mp4', 43, 'Loose.mp4', 0, 600000000, 'fixture')")
    var channel = ChannelDraft(name: "Course", orderMode: .custom, entries: [.init(kind: .videoGroup, refID: 42)])
    channel.number = 9
    let channelID = try ChannelStore(db: db).create(channel, now: isoNow())
    var collection = CollectionDraft(title: "Lessons")
    collection.entries = [.init(kind: .videoGroup, refID: 42)]
    let collectionID = try CollectionStore(db: db).create(collection, now: isoNow())
    try db.migrate()
    let original = try #require(try db.query("SELECT * FROM video_groups WHERE id = 42").first)
    #expect(original.bool("numbered_course") == true && original.bool("favorite") == true)
    #expect(try db.query("SELECT ref_id FROM channel_entries WHERE channel_id = ?", channelID).first?.int("ref_id") == 42)
    #expect(try CollectionStore(db: db).draft(id: collectionID)?.entries.first?.refID == 42)
    let sub = try #require(try db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'").first?.int("id"))
    let detail = try #require(try OnDemandQueries(db: db, provider: nil).detail(kind: "videoGroup", id: 42))
    #expect(detail.children.map(\.id) == [1, 2, 3, 4]) // old course order is unchanged
    #expect(detail.folders?.count == 2)
    #expect(detail.parent == nil)
    let loose = try #require(try OnDemandQueries(db: db, provider: nil).detail(kind: "videoGroup", id: 43))
    #expect(loose.children.map(\.id) == [5])
    #expect(loose.folders?.isEmpty == true)
    let child = try #require(try OnDemandQueries(db: db, provider: nil).detail(kind: "videoGroup", id: sub))
    #expect(child.children.map(\.id) == [2, 3]) // underscore is a literal path character
    #expect(child.parent?.id == 42)
    let index = try RuleIndex.load(db)
    #expect(index.videosByGroup[sub] == [2, 3])
    #expect(try ProgramList.expand([.init(kind: .videoGroup, refID: sub)], db: db).map(\.itemID) == [2, 3])
    #expect(try ProgramList.expand([.init(kind: .videoGroup, refID: 42)], db: db).map(\.itemID) == [1, 2, 3, 4])
    var selected = CollectionDraft(title: "Subfolder")
    selected.entries = [.init(kind: .videoGroup, refID: sub), .init(kind: .videoGroup, refID: 42)]
    #expect(Set(CollectionStore(db: db).play(selected, index: index).itemIDs) == Set([1, 2, 3, 4]))
    try db.transaction { try VideoHierarchy.rebuild(db) }
    #expect(try db.query("SELECT id FROM video_groups WHERE path = '/videos/Course/Part_A'").first?.int("id") == sub)
    #expect(try db.query("PRAGMA foreign_key_check").isEmpty)
    _ = try ChannelStore(db: db).create(ChannelDraft(name: "Part", number: 10, entries: [.init(kind: .videoGroup, refID: sub)]), now: isoNow())
    try db.run("UPDATE items SET problems = 'container' WHERE id = 2")
    let flagged = try LibraryQueries(db: db).page(tab: .flagged, search: nil, genre: nil, sort: nil, offset: 0, limit: 20)
    #expect(flagged.entries.first?.usedBy == ["9 Course", "10 Part"])
}

@Test func travelPlaybackBaseKeepsProviderRequestsAndCredentialsIsolated() async throws {
    let configuration = try JellyfinConfiguration(url: "http://internal:8096/jf", apiKey: "admin-fixture", userID: "user",
                                                  playbackToken: "viewer+&fixture", playbackURL: "https://nas.tail.test/media")
    let client = JellyfinClient(configuration: configuration) { request in
        #expect(request.url?.host == "internal")
        #expect(request.url?.path.hasPrefix("/jf/") == true)
        if request.url?.path.hasSuffix("Users/Me") == true {
            #expect(request.value(forHTTPHeaderField: "Authorization") == "MediaBrowser Token=\"viewer+&fixture\"")
            return HTTPResult(status: 200, data: Data(#"{"Id":"user","Policy":{"IsAdministrator":false,"EnableMediaPlayback":true}}"#.utf8))
        }
        #expect(request.value(forHTTPHeaderField: "Authorization") == "MediaBrowser Token=\"admin-fixture\"")
        return HTTPResult(status: 206, data: Data([1]))
    }
    #expect(client.streamURL(itemID: "media") == nil)
    await client.validatePlaybackCredential()
    let url = try #require(client.streamURL(itemID: "media"))
    #expect(url.host == "nas.tail.test" && url.path == "/media/Videos/media/stream.mp4")
    let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems
    #expect(query?.first(where: { $0.name == "api_key" })?.value == "viewer+&fixture")
    #expect(!url.absoluteString.contains("admin-fixture"))
    #expect(url.absoluteString.contains("viewer%2B%26fixture"))
    _ = try await client.readBytes(itemID: "media", range: 0...0)
    for invalid in ["file:///tmp/x", "http://user:key@host", "http://host?key=x", "http://host/#x"] {
        #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: "http://internal", apiKey: "key", playbackURL: invalid) }
    }
}

/// Stateful transport exercises the real adapter's HTTP contract without touching a library.
private actor MirrorFixture {
    var metadata: [String: String] = [:]
    var members: Set<String> = []
    var creates = 0
    var writes = 0
    var failAdd = false
    var loseCreateResponse = false
    var serverID = "server-fixture"
    func configure(failAdd: Bool = false, loseCreateResponse: Bool = false) { self.failAdd = failAdd; self.loseCreateResponse = loseCreateResponse }
    func changeServer() { serverID = "different-server" }
    func removeMarker() { metadata["marker"] = nil }
    func transport(_ request: URLRequest) throws -> HTTPResult {
        #expect(request.url?.host == "fixture.invalid")
        #expect(request.value(forHTTPHeaderField: "Authorization") == "MediaBrowser Token=\"fixture-key\"")
        let path = request.url!.path
        let query = Dictionary(uniqueKeysWithValues: URLComponents(url: request.url!, resolvingAgainstBaseURL: false)!.queryItems?.map { ($0.name, $0.value ?? "") } ?? [])
        let method = request.httpMethod ?? "GET"
        func result(_ object: Any, status: Int = 200) throws -> HTTPResult { HTTPResult(status: status, data: try JSONSerialization.data(withJSONObject: object)) }
        func item() -> [String: Any] { ["Id": "mirror", "Type": "BoxSet", "IsLocked": true, "Name": metadata["name"] ?? "", "ProviderIds": metadata["marker"].map { ["PrimeTimeCollection": $0] } ?? [:]] }
        if path == "/jf/System/Info/Public" { return try result(["Id": serverID, "Version": "10.11.0"]) }
        if path == "/jf/Items", query["parentId"] == "mirror" {
            return try result(["Items": members.sorted().map { ["Id": $0, "Name": $0, "Type": "Movie"] }, "TotalRecordCount": members.count])
        }
        if path == "/jf/Items" { return try result(["Items": metadata.isEmpty ? [] : [item()], "TotalRecordCount": metadata.isEmpty ? 0 : 1]) }
        if path == "/jf/Collections", method == "POST" {
            creates += 1; metadata["name"] = query["name"]
            if loseCreateResponse { loseCreateResponse = false; throw ConfigurationError("fixture-key should never escape") }
            return try result(["Id": "mirror"])
        }
        if path == "/jf/Items/mirror", method == "GET" { return try result(item()) }
        if path == "/jf/Items/mirror", method == "POST" {
            let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
            metadata["name"] = body["Name"] as? String
            metadata["marker"] = (body["ProviderIds"] as? [String: String])?["PrimeTimeCollection"]
            writes += 1; return HTTPResult(status: 204, data: Data())
        }
        if path == "/jf/Collections/mirror/Items" {
            let ids = Set((query["ids"] ?? "").split(separator: ",").map(String.init))
            if method == "POST" { if failAdd { return HTTPResult(status: 500, data: Data()) }; members.formUnion(ids) }
            else if method == "DELETE" { members.subtract(ids) }
            writes += 1; return HTTPResult(status: 204, data: Data())
        }
        Issue.record("Unexpected fixture request \(method) \(path)")
        return HTTPResult(status: 404, data: Data())
    }
}

@Test func jellyfinMirrorRecoversRetriesAndProtectsOwnership() async throws {
    let fixture = MirrorFixture()
    let client = JellyfinClient(configuration: try .init(url: "http://fixture.invalid/jf", apiKey: "fixture-key", userID: "user")) { try await fixture.transport($0) }
    await fixture.configure(loseCreateResponse: true)
    await #expect(throws: ConfigurationError.self) { try await client.mirrorCollection(marker: "owned", remoteID: nil, title: "Movies", itemIDs: ["m1"]) }
    _ = try await client.mirrorCollection(marker: "owned", remoteID: nil, title: "Movies", itemIDs: ["m1"])
    #expect(await fixture.creates == 1)
    #expect(await fixture.members == ["m1"])
    await fixture.configure(failAdd: true)
    await #expect(throws: JellyfinError.self) { try await client.mirrorCollection(marker: "owned", remoteID: "mirror", title: "Movies", itemIDs: ["m2"]) }
    #expect(await fixture.members == ["m1"]) // failed addition never removes the old members
    await fixture.configure()
    _ = try await client.mirrorCollection(marker: "owned", remoteID: "mirror", title: "Renamed", itemIDs: ["m2"])
    #expect(await fixture.members == ["m2"])
    #expect(await fixture.metadata["name"] == "Renamed · PrimeTime")
    let beforeRepeat = await fixture.writes
    _ = try await client.mirrorCollection(marker: "owned", remoteID: "mirror", title: "Renamed", itemIDs: ["m2"])
    #expect(await fixture.writes == beforeRepeat) // no metadata webhook loop on an unchanged mirror
    await fixture.removeMarker()
    let writes = await fixture.writes
    await #expect(throws: PublicationError.self) { try await client.mirrorCollection(marker: "owned", remoteID: "mirror", title: "Movies", itemIDs: []) }
    #expect(await fixture.writes == writes)
}

@Test func publicationsAreOptInReportUnsupportedAndKeepImportsSeparate() async throws {
    let db = try testDatabase()
    let fake = FakeProvider(); sampleLibrary(fake)
    await LibrarySync(db: db, provider: fake).runFull(trigger: "fixture")
    let fixture = MirrorFixture()
    let provider = JellyfinClient(configuration: try .init(url: "http://fixture.invalid/jf", apiKey: "fixture-key", userID: "user")) { try await fixture.transport($0) }
    let publisher = CollectionPublisher(db: db, provider: provider)
    var draft = CollectionDraft(title: "Smart shelf")
    draft.rule = SmartRule(expr: "MOVIE OR EPISODE")
    draft.ruleTypes = [.movie, .episode]
    let id = try CollectionStore(db: db).create(draft, now: isoNow())
    await publisher.refreshAll()
    #expect(await fixture.creates == 0)
    let status = try await publisher.configure(id, enabled: true)
    #expect(status.enabled && status.lastPublished != nil)
    #expect(status.message.contains("1 episode"))
    #expect(await fixture.members == ["m1", "m2"])
    #expect(try db.query("SELECT provider_id FROM provider_collections").map { $0.string("provider_id") } == ["c1"])
    let writes = await fixture.writes
    _ = try await publisher.configure(id, enabled: false)
    await publisher.refreshAll()
    #expect(await fixture.writes == writes)
    _ = try await publisher.configure(id, enabled: true)
    await fixture.changeServer()
    await publisher.refresh(id)
    #expect(try await publisher.status(id).message.contains("identity changed"))
    // Arbitrary transport error descriptions must not leak into persisted status.
    let failing = JellyfinClient(configuration: try .init(url: "http://fixture.invalid", apiKey: "fixture-key")) { _ in throw ConfigurationError("secret-value") }
    let other = CollectionPublisher(db: db, provider: failing)
    await other.refresh(id)
    #expect(try await !other.status(id).message.contains("secret-value"))
}

@Test func jellyfinMirrorPublishesWithTheAPIKeyAloneWhenNoPlaybackUserIsSaved() async throws {
    // The bundled install withdraws viewer sign-in, so a saved connection usually has no playback user.
    let fixture = MirrorFixture()
    let client = JellyfinClient(configuration: try .init(url: "http://fixture.invalid/jf", apiKey: "fixture-key"),
                                source: .saved) { try await fixture.transport($0) }
    _ = try await client.mirrorCollection(marker: "owned", remoteID: nil, title: "Movies", itemIDs: ["m1"])
    #expect(await fixture.members == ["m1"])
    #expect(await fixture.metadata["name"] == "Movies · PrimeTime")
}
