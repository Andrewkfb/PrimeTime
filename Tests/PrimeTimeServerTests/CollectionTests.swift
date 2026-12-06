import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private let decoder: JSONDecoder = {
    let decoder = JSONDecoder()
    decoder.dateDecodingStrategy = .iso8601
    return decoder
}()

private func decode<T: Decodable>(_ type: T.Type, _ response: TestResponse) throws -> T {
    try decoder.decode(T.self, from: Data(response.body.readableBytesView))
}

private func json(_ value: some Encodable) throws -> ByteBuffer {
    ByteBuffer(data: try JSONEncoder().encode(value))
}

@Test func collectionsResolveSortAndPlay() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let heat = try itemID(db, "m1"), alien = try itemID(db, "m2"), lost = try itemID(db, "s1"), pilot = try itemID(db, "e1")
    let course = try #require(try db.query("SELECT id FROM video_groups WHERE name = 'Course'").first?.int("id"))

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        // Hand-picked show and video group (live entries) plus a rule for every movie, sorted by hand.
        var draft = CollectionDraft(title: "Mixed Bag")
        draft.entries = [.init(kind: .series, refID: lost), .init(kind: .videoGroup, refID: course), .init(kind: .episode, refID: pilot)]
        draft.rule = SmartRule(rows: [RuleRow(field: "category", op: "any", value: .list(["Movie"]))])
        draft.ruleTypes = [.movie]
        var id = 0
        try await client.execute(uri: "/api/collections", method: .post, body: try json(draft)) { response in
            let detail = try decode(CollectionDetail.self, response)
            id = detail.id
            #expect(detail.summary.type == "mixed" && detail.summary.smart)
            // Hand-picked entries keep their order; rule matches follow, A to Z. The episode is listed (it was
            // picked by hand) but plays once, inside its live show.
            #expect(detail.items.map(\.refID) == [lost, course, pilot, alien, heat])
            #expect(detail.items.map(\.live) == [true, true, false, false, false])
            #expect(detail.ruleMatches == 2 && detail.fromRule == 1 && detail.skipped == 1) // Alien's MKV is skipped
            #expect(detail.plays.count == 5) // Pilot, three course videos, Heat
            #expect(detail.live == ["Lost", "Course"])
        }

        // Sorted by duration, reversed: item by item, longest first.
        draft.sortBy = .duration
        draft.direction = "reverse"
        try await client.execute(uri: "/api/collections/preview", method: .post,
                                 body: try json(CollectionPreviewRequest(id: id, draft: draft))) { response in
            let detail = try decode(CollectionDetail.self, response)
            #expect(detail.plays.first?.seconds ?? 0 >= detail.plays.last?.seconds ?? 0)
        }

        // A bad rule is refused with its position.
        draft.rule = SmartRule(expr: #"GENRE "Crime" AND"#)
        try await client.execute(uri: "/api/collections/\(id)", method: .put, body: try json(draft)) { response in
            #expect(response.status == .badRequest)
            #expect(String(buffer: response.body).contains("character 18"))
        }

        // On a channel, followed in its own order, the collection is one block: Random keeps it together.
        let channel = ChannelDraft(name: "Shuffle", orderMode: .random,
                                   entries: [.init(kind: .primeCollection, refID: id), .init(kind: .movie, refID: heat)])
        var channelID = 0
        try await client.execute(uri: "/api/channels", method: .post, body: try json(channel)) { response in
            let detail = try decode(ChannelDetail.self, response)
            channelID = detail.channel.id
            #expect(detail.followCollectionOrder)
            #expect(detail.entries.first?.subtitle?.hasPrefix("PrimeTime collection") == true)
        }
        let followed = try ProgramList.expand(ChannelStore(db: db).entries(channelID: channelID), db: db)
        #expect(Set(followed.compactMap(\.block)) == ["collection:\(id)"])
        #expect(followed.count == 5) // Heat plays once (inside the block)
        for day in ["2026-10-20", "2026-10-21", "2026-10-22"] {
            let builder = PlayoutBuilder(channelID: channelID, mode: .random, programs: followed, calendar: Calendar(identifier: .gregorian))
            let order = builder.sequence(day: day).map(\.itemID)
            #expect(order == followed.map(\.itemID)) // one block: nothing else to shuffle against
            _ = order
        }
        let mixed = try ProgramList.expand([.init(kind: .primeCollection, refID: id), .init(kind: .video, refID: try itemID(db, "vr"))],
                                           db: db, followCollectionOrder: true)
        let units = ProgramList.units(mixed)
        #expect(units.count == 2 && units[0].count == 5)
        let loose = try ProgramList.expand([.init(kind: .primeCollection, refID: id)], db: db, followCollectionOrder: false)
        #expect(loose.allSatisfy { $0.block == nil })

        // Deleting the collection takes it off the channel.
        try await client.execute(uri: "/api/collections/\(id)", method: .delete) { response in
            let deleted = try decode(CollectionDeleted.self, response)
            #expect(deleted.channels == [channelID])
        }
        let remaining = try ChannelStore(db: db).entries(channelID: channelID).map(\.kind)
        #expect(remaining == [.movie])
    }
}

@Test func ruleEntriesAndPreview() async throws {
    let (db, _, services, _) = try await playoutFixture()
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        let ok = RulePreviewRequest(rule: SmartRule(expr: #"VIDEO AND FOLDER "Course""#), types: nil, limit: nil)
        try await client.execute(uri: "/api/rules/preview", method: .post, body: try json(ok)) { response in
            let preview = try decode(RulePreview.self, response)
            #expect(preview.error == nil && preview.count == 3 && preview.byKind == ["video": 3])
            #expect(preview.convertible && preview.match == .all && preview.rows?.count == 2)
        }
        let bad = RulePreviewRequest(rule: SmartRule(expr: #"(GENRE "Crime""#), types: [.movie], limit: nil)
        try await client.execute(uri: "/api/rules/preview", method: .post, body: try json(bad)) { response in
            let preview = try decode(RulePreview.self, response)
            #expect(preview.position == 15 && !preview.convertible)
        }
        let rows = RulePreviewRequest(rule: SmartRule(match: .any, rows: [RuleRow(field: "genre", op: "any", value: .list(["Crime"])),
                                                                         RuleRow(field: "watched", op: "is", value: .bool(true))]),
                                      types: [.movie], limit: nil)
        try await client.execute(uri: "/api/rules/preview", method: .post, body: try json(rows)) { response in
            let preview = try decode(RulePreview.self, response)
            // Watched was retired: the rule is flagged and matches nothing.
            #expect(preview.expression == #"GENRE "Crime" OR WATCHED"# && preview.count == 0 && preview.retired)
        }
        try await client.execute(uri: "/api/rules/suggestions?field=folder", method: .get) { response in
            let folders = try decode(SuggestionList.self, response).values
            #expect(folders.contains("Course/Extras"))
        }

        // A channel's own rule: every video in the Course folder, in filename order.
        let rule = SmartRule(rows: [RuleRow(field: "folder", op: "any", value: .list(["Course"]))])
        let channel = ChannelDraft(name: "Lectures", entries: [ChannelEntry(kind: .rule, refID: 0, rule: rule, ruleTypes: [.video])])
        try await client.execute(uri: "/api/channels", method: .post, body: try json(channel)) { response in
            let detail = try decode(ChannelDetail.self, response)
            #expect(detail.entries.first?.subtitle == "Folder is Course" && detail.entries.first?.playableCount == 3)
            let entries = try ChannelStore(db: db).entries(channelID: detail.channel.id)
            #expect(entries.first?.rule == rule)
        }
        let empty = ChannelDraft(name: "Empty rule", entries: [ChannelEntry(kind: .rule, refID: 0, rule: SmartRule())])
        try await client.execute(uri: "/api/channels", method: .post, body: try json(empty)) { response in
            #expect(response.status == .badRequest)
        }
    }
}

@Test func batchEditPreviewsThenApplies() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let heat = try itemID(db, "m1"), pilot = try itemID(db, "e1")
    let edits = [MetadataEdit(field: .genres, op: "add", values: ["Classic", "crime"]),
                 MetadataEdit(field: .officialRating, op: "set", values: ["R"])]
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/library/batch", method: .post,
                                 body: try json(BatchRequest(itemIDs: [heat, pilot], edits: edits, apply: false))) { response in
            let result = try decode(BatchResult.self, response)
            #expect(!result.applied && result.changed == 2)
            let first = try #require(result.items.first { $0.id == heat })
            #expect(first.before["genres"] == ["Crime", "Drama"] && first.after["genres"] == ["Crime", "Drama", "Classic"])
            #expect(first.after["officialRating"] == ["R"] && first.before["tags"] == nil)
        }
        try await client.execute(uri: "/api/library/batch", method: .post,
                                 body: try json(BatchRequest(itemIDs: [heat], edits: edits, apply: true))) { response in
            let result = try decode(BatchResult.self, response)
            #expect(result.applied && result.changed == 1 && result.failed == 0)
        }
        // The change came back through the sync.
        let row = try #require(try db.query("SELECT genres, official_rating FROM items WHERE id = ?", heat).first)
        #expect(row.string("genres") == #"["Crime","Drama","Classic"]"# && row.string("official_rating") == "R")
        try await client.execute(uri: "/api/library/batch", method: .post,
                                 body: try json(BatchRequest(itemIDs: [heat], edits: [MetadataEdit(field: .tags, op: "add", values: [])]))) { response in
            #expect(response.status == .badRequest)
        }
    }
    var item: [String: Any] = ["Genres": ["A"], "Studios": [["Name": "Pixar", "Id": "x"]], "Other": 1]
    MetadataEdit.apply([MetadataEdit(field: .studios, op: "remove", values: ["pixar"]), MetadataEdit(field: .officialRating, op: "clear", values: [])],
                       to: &item)
    #expect((item["Studios"] as? [[String: String]])?.isEmpty == true && item["OfficialRating"] is NSNull && item["Other"] as? Int == 1)
}

@Test func fanartLogosRankEnglishAndLikes() async {
    let body = #"{"hdtvlogo":[{"url":"https://assets.fanart.tv/a.png","lang":"de","likes":"9"},{"url":"https://assets.fanart.tv/b.png","lang":"en","likes":"2"},{"url":"https://assets.fanart.tv/c.png","lang":"en","likes":"5"}]}"#
    let client = FanartClient(apiKey: "test") { request in
        #expect(request.url?.absoluteString == "https://webservice.fanart.tv/v3/tv/123?api_key=test")
        return HTTPResult(status: 200, headers: [:], data: Data(body.utf8))
    }
    let logos = await client.logos(movieTMDB: nil, showTVDB: "123", title: "Lost")
    #expect(logos.map(\.url) == ["https://assets.fanart.tv/c.png", "https://assets.fanart.tv/b.png"])
    let none = await client.logos(movieTMDB: nil, showTVDB: nil, title: "Nothing")
    #expect(none.isEmpty)
}

@Test func jellyfinCollectionsAreReadOnlyAndCopyable() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let favourites = try #require(try db.query("SELECT id FROM provider_collections WHERE title = 'Favourites'").first?.int("id"))
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/collections", method: .get) { response in
            let list = try decode(CollectionList.self, response)
            #expect(list.jellyfin.map(\.title) == ["Favourites"] && list.collections.isEmpty)
        }
        try await client.execute(uri: "/api/jellyfin-collections/\(favourites)", method: .get) { response in
            let detail = try decode(JellyfinCollectionDetail.self, response)
            #expect(detail.items.map(\.title) == ["Heat", "Lost"] && detail.webURL?.hasPrefix("http://fake/web/") == true)
        }
        try await client.execute(uri: "/api/collections/from-jellyfin/\(favourites)", method: .post) { response in
            let copy = try decode(CollectionDetail.self, response)
            #expect(copy.draft.title == "Favourites" && copy.draft.entries.map(\.kind) == [.movie, .series] && copy.summary.type == "mixed")
        }
        try await client.execute(uri: "/api/collections/\(favourites)/channel", method: .post,
                                 body: ByteBuffer(string: #"{"kind":"collection"}"#)) { response in
            let channel = try decode(ChannelDetail.self, response)
            #expect(channel.entries.map(\.kind) == [.collection] && channel.channel.name == "Favourites")
        }
    }
}

@Test func jellyfinBulkImportKeepsOrderedSnapshotsAcrossFailuresAndConcurrentRetries() async throws {
    let (db, _, services, _) = try await playoutFixture()
    let first = try #require(try db.query("SELECT id FROM provider_collections WHERE provider_id = 'c1'").first?.int("id"))
    let second = Int(try db.insert("INSERT INTO provider_collections (provider_id, title, sort_title) VALUES ('c2', 'Favourites', 'favourites')"))
    let invalid = Int(try db.insert("INSERT INTO provider_collections (provider_id, title, sort_title) VALUES ('c3', ?, 'invalid')",
                                    String(repeating: "a", count: 81)))
    let heat = try itemID(db, "m1"), alien = try itemID(db, "m2"), lost = try itemID(db, "s1")
    try db.run("UPDATE items SET missing = 1 WHERE id = ?", alien)
    for (position, id) in [lost, alien, heat].enumerated() {
        try db.run("INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (?, ?, ?)", second, position, id)
    }

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        @Sendable func importIDs(_ ids: [Int]) async throws -> [JellyfinImportResult] {
            try await client.execute(uri: "/api/collections/from-jellyfin", method: .post, body: try json(JellyfinImportRequest(ids: ids))) { response in
                #expect(response.status == .ok)
                return try decode(JellyfinImportResponse.self, response).results
            }
        }

        let results = try await importIDs([first, invalid, second, first])
        #expect(results.map(\.jellyfinID) == [first, invalid, second])
        #expect(results.map(\.status) == [.imported, .failed, .imported])
        #expect(results[1].message?.contains("80 characters") == true)
        let firstCopy = try #require(results[0].collectionID), secondCopy = try #require(results[2].collectionID)
        #expect(firstCopy != secondCopy)
        let store = CollectionStore(db: db)
        #expect(try store.draft(id: firstCopy)?.entries.map(\.refID) == [heat, lost])
        var edited = try #require(try store.draft(id: secondCopy))
        #expect(edited.entries.map(\.refID) == [lost, heat])
        edited.title = "My own order"
        edited.entries.reverse()
        try db.transaction { try store.update(id: secondCopy, edited, now: isoNow()) }
        try db.run("UPDATE provider_collections SET missing = 1 WHERE id = ?", second)
        #expect(try await importIDs([second]).first?.collectionID == secondCopy)
        #expect(try store.draft(id: secondCopy)?.entries.map(\.refID) == [heat, lost])
        #expect(try store.draft(id: secondCopy)?.title == "My own order")

        try db.run("UPDATE provider_collections SET title = 'Repaired' WHERE id = ?", invalid)
        async let firstRetry = importIDs([first, invalid])
        async let secondRetry = importIDs([invalid])
        let (retry, concurrent) = try await (firstRetry, secondRetry)
        #expect(retry[0].status == .skipped && retry[0].collectionID == firstCopy)
        #expect([retry[1].status, concurrent[0].status].filter { $0 == .imported }.count == 1)
        #expect(retry[1].collectionID == concurrent[0].collectionID)
        #expect(try db.query("SELECT COUNT(*) AS n FROM collections").first?.int("n") == 3)
        #expect(try db.query("SELECT COUNT(*) AS n FROM provider_collection_items WHERE collection_id = ?", second).first?.int("n") == 3)
        try await client.execute(uri: "/api/collections", method: .get) { response in
            let list = try decode(CollectionList.self, response)
            #expect(list.jellyfin.first(where: { $0.id == first })?.importedCollectionID == firstCopy)
        }
    }
}
