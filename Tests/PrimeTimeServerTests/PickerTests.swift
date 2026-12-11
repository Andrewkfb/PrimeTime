import Foundation
import Hummingbird
import HummingbirdTesting
import Testing
@testable import PrimeTimeServer

@Test func pickerSearchPaginatesStableMatchesAndPreservesSearchFilters() async throws {
    let db = try testDatabase()
    try db.transaction {
        for id in 1...65 {
            try db.run("""
                INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
                VALUES (?, ?, 'movie', 'Holiday 100% Film', 'shared title', 'now', 600000000)
                """, id, "movie-\(id)")
        }
        try db.run("""
            INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, missing) VALUES
            (66, 'wrong-title', 'movie', 'Holiday 1000 Film', 'shared title', 'now', 0),
            (67, 'missing', 'movie', 'Holiday 100% Film', 'shared title', 'now', 1),
            (68, 'show', 'series', 'A Holiday Series', 'shared title', 'now', 0)
            """)
        try db.run("""
            INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, series_id, runtime_ticks)
            VALUES (69, 'episode', 'episode', 'Pilot', 'pilot', 'now', 68, 600000000)
            """)
        try db.run("INSERT INTO collections (id, title, created_at, updated_at) VALUES (4, 'Test collection', 'now', 'now')")
        try db.run("INSERT INTO provider_collections (id, provider_id, title, sort_title) VALUES (4, 'collection', 'Test collection', 'test collection')")
        try db.run("INSERT INTO libraries (id, provider_id, name, locations) VALUES (1, 'videos', 'Videos', '[]')")
        try db.run("INSERT INTO video_groups (id, name, path, library_id) VALUES (1, 'Holiday Folder', '/holiday', 1)")
        try db.run("""
            INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, video_group_id, runtime_ticks)
            VALUES (70, 'video', 'video', 'Holiday Video', 'holiday video', 'now', 1, 600000000)
            """)
    }

    let services = AppServices(provider: nil, db: db)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        let base = "/api/library/search"
        for (query, total, offset, ids) in [
            ("kind=movie&q=100%25", 65, 0, Array(1...60)),
            ("kind=movie&q=100%25&offset=60", 65, 60, Array(61...65)),
            ("kind=movie&q=100%25&offset=120", 65, 120, []),
            ("kind=episode&q=A", 0, 0, []),
            ("kind=episode&q=Holiday", 1, 0, [69]),
            ("kind=videoSources&q=H", 1, 0, [1]),
            ("kind=videoSources&q=Holiday", 2, 0, [1, 70]),
        ] {
            try await client.execute(uri: "\(base)?\(query)", method: .get) { response in
                #expect(response.status == .ok)
                let page = try JSONDecoder().decode(PickerPage.self, from: Data(response.body.readableBytesView))
                #expect(page.total == total)
                #expect(page.offset == offset)
                #expect(page.results.map(\.refID) == ids)
            }
        }
        for (pagination, kinds) in [
            ("", [EntryKind.primeCollection, .collection]),
            ("&limit=1", [EntryKind.primeCollection]),
            ("&limit=1&offset=1", [EntryKind.collection]),
        ] {
            try await client.execute(uri: "\(base)?kind=collections\(pagination)", method: .get) { response in
                #expect(response.status == .ok)
                let page = try JSONDecoder().decode(PickerPage.self, from: Data(response.body.readableBytesView))
                #expect(page.total == 2)
                #expect(page.results.map(\.kind) == kinds)
            }
        }
    }
}
