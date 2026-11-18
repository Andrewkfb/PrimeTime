import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import NIOCore
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

private actor LiveStub {
    var phase = 0
    var resolves = 0
    var requests: [String] = []

    func offline() { phase = 1 }

    func respond(_ request: URLRequest) throws -> Data {
        let url = request.url!
        requests.append(url.absoluteString)
        let text: String
        switch (url.host!, url.path) {
        case ("id.twitch.tv", "/oauth2/token"):
            #expect(request.httpMethod == "POST")
            #expect(String(data: request.httpBody ?? Data(), encoding: .utf8)?.contains("grant_type=client_credentials") == true)
            text = #"{"access_token":"token","expires_in":3600}"#
        case ("api.twitch.tv", "/helix/streams"):
            #expect(request.value(forHTTPHeaderField: "Client-Id") == "client")
            #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token")
            text = phase == 0 ? #"{"data":[{"title":"Playing now","started_at":"2026-10-23T18:00:00Z","type":"live"}]}"# : #"{"data":[]}"#
        case ("www.googleapis.com", "/youtube/v3/channels"):
            #expect(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "forHandle" })?.value == "@Creator")
            text = #"{"items":[{"id":"UC1234567890123456789012"}]}"#
        case ("www.youtube.com", "/feeds/videos.xml"):
            #expect(url.query?.contains("channel_id=UC1234567890123456789012") == true)
            text = #"<?xml version="1.0"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"><entry><yt:videoId>abcdefghijk</yt:videoId></entry></feed>"#
        case ("www.googleapis.com", "/youtube/v3/videos"):
            #expect(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "part" })?.value == "snippet,liveStreamingDetails")
            text = phase == 0
                ? #"{"items":[{"id":"abcdefghijk","snippet":{"title":"Live concert","liveBroadcastContent":"live"},"liveStreamingDetails":{"actualStartTime":"2026-10-23T18:00:00Z"}}]}"#
                : #"{"items":[{"id":"abcdefghijk","snippet":{"title":"Live concert","liveBroadcastContent":"none"},"liveStreamingDetails":{"actualStartTime":"2026-10-23T18:00:00Z","actualEndTime":"2026-10-23T19:00:00Z"}}]}"#
        case ("streamlink", "/resolve"):
            #expect(url.query?.contains("quality=720p") == true)
            resolves += 1
            text = "{\"url\":\"https://cdn.example/live\(resolves).m3u8\"}"
        default:
            throw LiveError.invalidResponse
        }
        return Data(text.utf8)
    }
}

@Test func liveCreatorValidationAndPersistence() throws {
    let twitch = try LiveCreator(url: "https://www.twitch.tv/Some_Name", quality: .p720)
    #expect(twitch.platform == .twitch && twitch.twitchLogin == "some_name")
    let youtube = try LiveCreator(url: "@Creator")
    #expect(youtube.platform == .youtube && youtube.youtubeHandle == "@Creator")
    #expect((try LiveCreator(url: "@Créateur")).platform == .youtube)
    #expect((try LiveCreator(url: "UC1234567890123456789012")).youtubeID == "UC1234567890123456789012")
    #expect(try JSONDecoder().decode(LiveCreator.self, from: Data(#"{"url":"@Creator","quality":"720p"}"#.utf8)).quality == .p720)
    #expect(throws: DecodingError.self) {
        try JSONDecoder().decode(LiveCreator.self, from: Data(#"{"url":"@Creator","platform":"twitch"}"#.utf8))
    }
    #expect(throws: ChannelValidationError.self) { try LiveCreator(url: "https://evil.example/creator") }
    #expect(throws: ChannelValidationError.self) { try LiveCreator(url: "http://www.twitch.tv/name") }
    #expect(throws: ChannelValidationError.self) { try LiveCreator(url: "https://www.twitch.tv/name?redirect=evil") }
    let db = try Database(path: ":memory:"); try db.migrate()
    let store = ChannelStore(db: db)
    let id = try store.create(ChannelDraft(name: "Creator", liveCreator: twitch), now: "now")
    #expect(try store.draft(id: id)?.liveCreator == twitch)
    #expect(try store.detail(id: id, seedDay: nil)?.liveCreator == twitch)
    try store.update(id: id, ChannelDraft(name: "Creator", number: 101), now: "later")
    #expect(try store.liveCreator(channelID: id) == nil)
}

@Test func twitchStatusResolutionAndOfflineFallback() async throws {
    let stub = LiveStub()
    let config = try LiveConfiguration(environment: ["TWITCH_CLIENT_ID": "client", "TWITCH_CLIENT_SECRET": "secret",
                                                  "STREAMLINK_URL": "http://streamlink:8080"])
    let liveDB = try Database(path: ":memory:"); try liveDB.migrate()
    try SettingsStore(db: liveDB).setLiveEnabled(true)
    let monitor = LiveMonitor(configuration: config, http: LiveHTTP(send: { try await stub.respond($0) }), db: liveDB)
    let creator = try LiveCreator(url: "https://www.twitch.tv/some_name", quality: .p720)
    await monitor.refresh(channelID: 4, creator: creator)
    let live = await monitor.status(channelID: 4, creator: creator)
    #expect(live.state == "live" && live.title == "Playing now")
    #expect(try await monitor.resolve(channelID: 4, creator: creator).absoluteString == "https://cdn.example/live1.m3u8")
    #expect(try await monitor.resolve(channelID: 4, creator: creator).absoluteString == "https://cdn.example/live2.m3u8")
    await stub.offline()
    await monitor.refresh(channelID: 4, creator: creator)
    #expect(await monitor.status(channelID: 4, creator: creator).state == "offline")
    await #expect(throws: LiveError.self) { try await monitor.resolve(channelID: 4, creator: creator) }
}

@Test func youtubeRSSAndVideoDetailsDetectStreamEnd() async throws {
    let stub = LiveStub()
    let config = try LiveConfiguration(environment: ["YOUTUBE_API_KEY": "key"])
    let liveDB = try Database(path: ":memory:"); try liveDB.migrate()
    try SettingsStore(db: liveDB).setLiveEnabled(true)
    let monitor = LiveMonitor(configuration: config, http: LiveHTTP(send: { try await stub.respond($0) }), db: liveDB)
    let creator = try LiveCreator(url: "@Creator")
    await monitor.refresh(channelID: 2, creator: creator)
    #expect(await monitor.status(channelID: 2, creator: creator).title == "Live concert")
    await stub.offline()
    await monitor.refresh(channelID: 2, creator: creator)
    #expect(await monitor.status(channelID: 2, creator: creator).state == "offline")
    let requests = await stub.requests
    #expect(requests.filter { $0.contains("/youtube/v3/channels") }.count == 1) // handle lookup is cached
    #expect(requests.filter { $0.contains("/youtube/v3/videos") }.count == 2)
}

@Test func liveOverlayReplacesFutureAiringsButRestoresStoredFallback() throws {
    let now = Date(timeIntervalSince1970: 1_800_000_000)
    let fallback = [Airing(id: 1, channelID: 3, start: now.addingTimeInterval(-600), end: now.addingTimeInterval(600),
                           itemID: 9, kind: "movie", title: "Fallback"),
                    Airing(id: 2, channelID: 3, start: now.addingTimeInterval(600), end: now.addingTimeInterval(1200),
                           itemID: 10, kind: "movie", title: "Next")]
    let live = LiveStatus(state: "live", title: "A stream", watchURL: "https://www.twitch.tv/name",
                          startedAt: now, checkedAt: now, message: nil)
    let overlaid = LiveOverlay.apply(fallback, channelID: 3, status: live, from: now.addingTimeInterval(-1200),
                                      to: now.addingTimeInterval(3600), now: now)
    #expect(overlaid.count == 2 && overlaid[0].itemID == 9 && overlaid[0].end == now)
    #expect(overlaid[1].airingKind == "live" && overlaid[1].itemID == 0 && overlaid[1].streamURL == nil)
    #expect(LiveOverlay.apply(fallback, channelID: 3,
                              status: LiveStatus(state: "offline", title: nil, watchURL: nil, startedAt: nil, checkedAt: now, message: nil),
                              from: now, to: now.addingTimeInterval(3600), now: now) == fallback)
}

@Test func liveGuideNowAndStreamRoutesReturnToFallback() async throws {
    let stub = LiveStub()
    let config = try LiveConfiguration(environment: ["TWITCH_CLIENT_ID": "client", "TWITCH_CLIENT_SECRET": "secret",
                                                  "STREAMLINK_URL": "http://streamlink:8080"])
    let liveDB = try Database(path: ":memory:"); try liveDB.migrate()
    try SettingsStore(db: liveDB).setLiveEnabled(true)
    let monitor = LiveMonitor(configuration: config, http: LiveHTTP(send: { try await stub.respond($0) }), db: liveDB)
    let creator = try LiveCreator(url: "https://www.twitch.tv/some_name", quality: .p720)
    let db = try Database(path: ":memory:"); try db.migrate()
    let id = try ChannelStore(db: db).create(ChannelDraft(name: "Creator", liveCreator: creator), now: "now")
    try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at) VALUES (9, 'movie', 'movie', 'Fallback', 'Fallback', 'now')")
    let now = Int(Date().timeIntervalSince1970)
    try db.run("INSERT INTO airings (channel_id, start, end, item_id, seq_index) VALUES (?, ?, ?, 9, 0)", id, now - 3600, now + 3600)
    await monitor.refresh(channelID: id, creator: creator)
    let decoder = JSONDecoder(); decoder.dateDecodingStrategy = .iso8601
    let services = AppServices(provider: nil, db: db, live: monitor)
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        let uri = "/api/guide?from=\(now - 3600)&to=\(now + 3600)&raw=1"
        try await client.execute(uri: uri, method: .get) { response in
            let guide = try decoder.decode(GuideResponse.self, from: Data(response.body.readableBytesView))
            #expect(guide.channels[0].airings.last?.airingKind == "live")
            #expect(!guide.channels[0].airings.contains(where: { $0.itemID == 9 && $0.end > Date() }))
        }
        try await client.execute(uri: "/api/now?id=\(id)", method: .get) { response in
            let result = try decoder.decode(NowResponse.self, from: Data(response.body.readableBytesView))
            #expect(result.current?.airingKind == "live")
        }
        try await client.execute(uri: "/api/channels/\(id)/live/stream", method: .get) { response in
            let json = try #require(JSONSerialization.jsonObject(with: Data(response.body.readableBytesView)) as? [String: String])
            #expect(json["url"] == "https://cdn.example/live1.m3u8")
        }
        await stub.offline()
        await monitor.refresh(channelID: id, creator: creator)
        try await client.execute(uri: "/api/now?id=\(id)", method: .get) { response in
            let result = try decoder.decode(NowResponse.self, from: Data(response.body.readableBytesView))
            #expect(result.current?.itemID == 9)
            #expect(result.current?.airingKind == "program")
        }
        try await client.execute(uri: uri, method: .get) { response in
            let guide = try decoder.decode(GuideResponse.self, from: Data(response.body.readableBytesView))
            #expect(guide.channels[0].airings.count == 1)
            #expect(guide.channels[0].airings[0].itemID == 9)
        }
    }
}

@Test func liveStreamingIsOptInAndDisablingClearsCachedStatus() async throws {
    let db = try Database(path: ":memory:"); try db.migrate()
    let settings = SettingsStore(db: db)
    let stub = LiveStub()
    let monitor = LiveMonitor(configuration: try LiveConfiguration(environment: [
        "TWITCH_CLIENT_ID": "client", "TWITCH_CLIENT_SECRET": "secret", "STREAMLINK_URL": "http://streamlink:8080"
    ]), http: LiveHTTP(send: { try await stub.respond($0) }), db: db)
    let creator = try LiveCreator(url: "https://www.twitch.tv/some_name", quality: .p720)
    #expect(try !settings.liveEnabled())
    await monitor.poll([(1, creator)])
    await monitor.refresh(channelID: 1, creator: creator)
    #expect(await stub.requests.isEmpty)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "disabled")
    try settings.setLiveEnabled(true)
    #expect(try SettingsStore(db: db).liveEnabled())
    await monitor.refresh(channelID: 1, creator: creator)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "live")
    try settings.setLiveEnabled(false)
    await monitor.settingsChanged()
    let count = await stub.requests.count
    await monitor.poll([(1, creator)])
    await #expect(throws: LiveError.self) { try await monitor.resolve(channelID: 1, creator: creator) }
    _ = await monitor.diagnostics()
    #expect(await stub.requests.count == count)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "disabled")
    try settings.setLiveEnabled(true)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "checking")
}

@Test func liveFeatureSettingsRoutesPersistToggle() async throws {
    let db = try Database(path: ":memory:"); try db.migrate()
    try await Application(router: makeRouter(services: AppServices(provider: nil, db: db))).test(.router) { client in
        try await client.execute(uri: "/api/settings/live", method: .get) { response in
            let settings = try JSONDecoder().decode(LiveFeatureSettings.self, from: Data(response.body.readableBytesView))
            #expect(settings.enabled == false)
        }
        for enabled in [true, false] {
            try await client.execute(uri: "/api/settings/live", method: .put,
                                     body: ByteBuffer(string: "{\"enabled\":\(enabled)}")) { response in
                #expect(response.status == .ok)
                let saved = try SettingsStore(db: db).liveEnabled()
                #expect(saved == enabled)
            }
        }
    }
}

private actor RejectedTwitchToken {
    var tokens = 0
    var streams = 0
    func send(_ request: URLRequest) throws -> Data {
        if request.url?.host == "id.twitch.tv" {
            tokens += 1
            return Data("{\"access_token\":\"token\(tokens)\",\"expires_in\":3600}".utf8)
        }
        streams += 1
        if streams == 1 { throw LiveError.httpStatus(401) }
        #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer token2")
        return Data(#"{"data":[]}"#.utf8)
    }
}

@Test func rejectedTwitchTokenIsReplacedOnNextCheck() async throws {
    let stub = RejectedTwitchToken()
    let db = try testDatabase()
    try SettingsStore(db: db).setLiveEnabled(true)
    let monitor = LiveMonitor(configuration: try LiveConfiguration(environment: ["TWITCH_CLIENT_ID": "client", "TWITCH_CLIENT_SECRET": "secret"]),
                              http: LiveHTTP(send: { try await stub.send($0) }), db: db)
    let creator = try LiveCreator(url: "https://www.twitch.tv/example")
    await monitor.refresh(channelID: 1, creator: creator)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "unavailable")
    await monitor.refresh(channelID: 1, creator: creator)
    #expect(await monitor.status(channelID: 1, creator: creator).state == "offline")
    #expect(await stub.tokens == 2)
}
