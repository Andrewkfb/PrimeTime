import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import HTTPTypes
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func privateTunerUsesScheduledSourceAndKeepsMediaOffThePublicRouter() async throws {
    let db = try testDatabase()
    try db.run("""
        INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
        VALUES (100, 'tuner-item', 'movie', 'Fixture', 'Fixture', 'fixture', 36000000000)
        """)
    let channel = try ChannelStore(db: db).create(ChannelDraft(name: "Fixture", number: 101), now: "fixture")
    let now = Int(Date().timeIntervalSince1970)
    try db.run("""
        INSERT INTO airings (id, channel_id, start, end, item_id, seq_index, in_point, out_point, loop, airing_kind)
        VALUES (1, ?, ?, ?, 100, 0, 12, 34, 1, 'fallback')
        """, channel, now - 10, now + 30)
    let configuration = try JellyfinConfiguration(url: "http://internal:8096/jellyfin", apiKey: "fixture-key",
                                                   userID: "fixture-user", playbackToken: "legacy-token",
                                                   playbackURL: "http://public:8096")
    let provider = JellyfinClient(configuration: configuration) { _ in
        HTTPResult(status: 200, data: Data(#"{"Id":"fixture-user","Policy":{"IsAdministrator":false,"EnableMediaPlayback":true}}"#.utf8))
    }
    await provider.validatePlaybackCredential()
    #expect(provider.streamURL(itemID: "tuner-item") != nil)
    let services = AppServices(provider: provider, db: db, usesPrivateTuner: true)
    let route = "/v1/channels/\(channel)/airings/1/source"
    let privateRouter = makeTunerRouter(services: services, clock: { Date(timeIntervalSince1970: Double(now)) }) { request in
        #expect(request.url?.absoluteString == "http://internal:8096/jellyfin/Videos/tuner-item/stream?static=true")
        #expect(request.value(forHTTPHeaderField: "Authorization") == #"MediaBrowser Token="fixture-key""#)
        #expect(request.value(forHTTPHeaderField: "Cookie") == nil)
        let range = request.value(forHTTPHeaderField: "Range")
        if range == "bytes=100-150" {
            return TunerSourceResponse(status: 416, headers: [.contentRange: "bytes */100"], body: .init(byteBuffer: ByteBuffer(string: "redact")))
        }
        #expect(range == "bytes=12-14" || range == "bytes=0-0")
        return TunerSourceResponse(status: 206, headers: [.contentRange: "bytes 12-14/100", .contentLength: "3",
                                                         .contentType: "video/x-matroska", .acceptRanges: "bytes",
                                                         .setCookie: "fixture-key", .location: "http://private/"],
                                   body: .init(byteBuffer: ByteBuffer(string: "xyz")))
    }

    try await Application(router: privateRouter).test(.router) { client in
        try await client.execute(uri: "/v1/channels/\(channel)/now", method: .get) { response in
            let data = try #require(JSONSerialization.jsonObject(with: Data(buffer: response.body)) as? [String: Any])
            let current = try #require(data["current"] as? [String: Any])
            #expect(current["sourcePath"] as? String == route)
            #expect(current["inPoint"] as? Int == 12 && current["outPoint"] as? Int == 34)
            #expect(current["airingKind"] as? String == "fallback" && current["loop"] as? Bool == true)
            #expect(current["streamURL"] == nil)
        }
        for method in [HTTPRequest.Method.get, .head] {
            try await client.execute(uri: route, method: method, headers: [.range: "bytes=12-14", .cookie: "ignored"]) { response in
                #expect(response.status == .partialContent)
                #expect(response.headers[.contentRange] == "bytes 12-14/100")
                #expect(response.headers[.contentLength] == "3")
                #expect(response.headers[.setCookie] == nil && response.headers[.location] == nil)
                #expect(String(buffer: response.body) == (method == .head ? "" : "xyz"))
            }
        }
        try await client.execute(uri: route, method: .get, headers: [.range: "bytes=100-150"]) { response in
            #expect(response.status == .rangeNotSatisfiable && response.headers[.contentRange] == "bytes */100")
            #expect(response.body.readableBytes == 0)
        }
        try await client.execute(uri: route, method: .get, headers: [.range: "bytes=0-1,3-4"]) {
            #expect($0.status == .badRequest)
        }
        try await client.execute(uri: "/v1/channels/999/airings/1/source", method: .get) { #expect($0.status == .notFound) }
        try await client.execute(uri: "/v1/source-status", method: .get) {
            #expect(String(buffer: $0.body).contains("available"))
        }
    }

    try await Application(router: makeRouter(services: services)).test(.router) { client in
        for endpoint in [route, "/api/ondemand", "/api/settings/appletv", "/api/setup", "/api/channels/\(channel)/live/stream"] {
            try await client.execute(uri: endpoint, method: .get) { #expect($0.status == .notFound) }
        }
        for endpoint in ["/api/setup/jellyfin/viewer", "/api/setup/tv-connected", "/api/items/100/played", "/api/playback/problems"] {
            try await client.execute(uri: endpoint, method: .post) { #expect($0.status == .notFound) }
        }
        for endpoint in ["/api/now?id=\(channel)", "/api/guide", "/api/guide.xml"] {
            try await client.execute(uri: endpoint, method: .get) { response in
                #expect(response.status == .ok)
                let body = String(buffer: response.body)
                #expect(!body.contains("legacy-token") && !body.contains("fixture-key") && !body.contains("sourcePath"))
            }
        }
    }
}
