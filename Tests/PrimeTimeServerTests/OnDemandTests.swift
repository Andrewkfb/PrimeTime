import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private func decoded<T: Decodable>(_ type: T.Type, _ response: TestResponse) throws -> T {
    let decoder = JSONDecoder()
    decoder.dateDecodingStrategy = .iso8601
    return try decoder.decode(type, from: Data(response.body.readableBytesView))
}

private func encoded(_ value: some Encodable) throws -> ByteBuffer {
    ByteBuffer(data: try JSONEncoder().encode(value))
}

@Test func onDemandShelvesDetailsCourseAndReporting() async throws {
    let (db, provider, services, _) = try await playoutFixture()
    let movie = try itemID(db, "m1")
    let show = try itemID(db, "s1")
    let episode = try itemID(db, "e1")
    let group = try #require(try db.query("SELECT id FROM video_groups WHERE name = 'Course'").first?.int("id"))
    try db.run("UPDATE items SET position_ticks = ?, last_played = ? WHERE id = ?", 300_000_000, isoNow(), movie)
    try db.run("UPDATE video_groups SET provider_id = ? WHERE id = ?", "folder-1", group)

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/ondemand", method: .get) { response in
            let home = try decoded(OnDemandHome.self, response)
            #expect(home.shelves.map(\.title) == ["Continue Watching", "Movies", "TV Shows", "Videos", "Collections"])
            #expect(home.shelves[0].items.first?.id == movie)
            #expect(home.shelves[2].items.contains(where: { $0.id == show }))
            #expect(home.shelves[3].items.contains(where: { $0.id == group }))
        }
        try await client.execute(uri: "/api/ondemand/series/\(show)", method: .get) { response in
            let detail = try decoded(OnDemandDetail.self, response)
            #expect(detail.children.first?.id == episode)
            #expect(detail.nextItemID == episode)
        }
        try await client.execute(uri: "/api/ondemand/videoGroup/\(group)", method: .get) { response in
            let detail = try decoded(OnDemandDetail.self, response)
            #expect(detail.children.count == 3)
            #expect(!detail.numberedCourse)
        }
        try await client.execute(uri: "/api/ondemand/groups/\(group)/course", method: .put,
                                 body: try encoded(["numbered": true])) { response in
            #expect(response.status == .noContent)
        }
        try await client.execute(uri: "/api/ondemand/videoGroup/\(group)/favorite", method: .put,
                                 body: try encoded(FavoriteRequest(favorite: true))) { response in
            let item = try decoded(OnDemandItem.self, response)
            #expect(item.favorite)
        }
        try await client.execute(uri: "/api/ondemand/videoGroup/\(group)", method: .get) { response in
            let detail = try decoded(OnDemandDetail.self, response)
            #expect(detail.numberedCourse)
        }
        try await client.execute(uri: "/api/ondemand/items/\(movie)/favorite", method: .put,
                                 body: try encoded(FavoriteRequest(favorite: true))) { response in
            let item = try decoded(OnDemandItem.self, response)
            #expect(item.favorite)
        }
        try await client.execute(uri: "/api/ondemand/items/\(movie)/playback", method: .post,
                                 body: try encoded(OnDemandPlaybackEvent(kind: .started, positionTicks: 300_000_000))) { response in
            #expect(response.status == .noContent)
        }
        try await client.execute(uri: "/api/ondemand/items/\(movie)/playback", method: .post,
                                 body: try encoded(OnDemandPlaybackEvent(kind: .stopped, positionTicks: 0, ended: true))) { response in
            #expect(response.status == .noContent)
        }
    }
    #expect(provider.favorites.last?.0 == "m1" && provider.favorites.last?.1 == true)
    #expect(provider.favorites.contains(where: { $0.0 == "folder-1" && $0.1 }))
    #expect(provider.playback.map(\.1.kind) == [.started, .stopped])
    #expect(try db.query("SELECT position_ticks, played FROM items WHERE id = ?", movie).first?.int64("position_ticks") == 0)
    #expect(try db.query("SELECT played FROM items WHERE id = ?", movie).first?.bool("played") == true)
}

@Test func jellyfinOnDemandWritesUseExpectedEndpoints() async throws {
    let configuration = try JellyfinConfiguration(url: "http://nas/jellyfin", apiKey: "key", userID: "viewer")
    let requests = RequestLog()
    let client = JellyfinClient(configuration: configuration) { request in
        await requests.append(request)
        if request.httpMethod == "GET" {
            return HTTPResult(status: 200, data: Data(#"{"PlaybackPositionTicks":0,"Played":false,"IsFavorite":false,"PlayCount":0}"#.utf8))
        }
        return HTTPResult(status: 204, data: Data())
    }
    try await client.setFavorite(itemID: "film", favorite: true)
    try await client.setFavorite(itemID: "film", favorite: false)
    try await client.reportPlayback(itemID: "film", event: .init(kind: .started, positionTicks: 100, sessionID: "session-1"))
    try await client.reportPlayback(itemID: "film", event: .init(kind: .progress, positionTicks: 200, sessionID: "session-1"))
    try await client.reportPlayback(itemID: "film", event: .init(kind: .stopped, positionTicks: 300, ended: true, sessionID: "session-1"))
    let entries = await requests.entries
    #expect(entries.prefix(2).map(\.method) == ["POST", "DELETE"])
    #expect(entries.filter { $0.path.contains("/Sessions/Playing") }.map(\.path) == [
        "/jellyfin/Sessions/Playing", "/jellyfin/Sessions/Playing/Progress", "/jellyfin/Sessions/Playing/Stopped"])
    #expect(entries.filter { $0.path.contains("/Sessions/Playing") }.allSatisfy {
        $0.session == "session-1" && $0.canSeek == true
    })
    #expect(entries.contains { $0.path == "/jellyfin/Users/viewer/Items/film/UserData" && $0.method == "POST" })
    #expect(entries.contains { $0.path == "/jellyfin/UserPlayedItems/film" && $0.method == "POST" })
}

private actor RequestLog {
    struct Entry: Sendable { var method: String; var path: String; var ended: Bool?; var session: String?; var canSeek: Bool? }
    var entries: [Entry] = []
    func append(_ request: URLRequest) {
        let body = request.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        entries.append(Entry(method: request.httpMethod ?? "", path: request.url?.path ?? "",
                             ended: body["PlayedToCompletion"] as? Bool,
                             session: body["PlaySessionId"] as? String, canSeek: body["CanSeek"] as? Bool))
    }
}
