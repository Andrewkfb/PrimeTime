import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func configurationWithoutJellyfinAndInvalidValues() throws {
    let config = try ServerConfiguration(environment: [:])
    #expect(config.jellyfin == nil)
    #expect(config.host == "127.0.0.1")
    #expect(config.databasePath == "data/primetime.sqlite")
    #expect(config.webhookSecret == nil)
    #expect(throws: ConfigurationError.self) { try ServerConfiguration(environment: ["PRIMETIME_PORT": "0"]) }
    #expect(throws: ConfigurationError.self) { try ServerConfiguration(environment: ["JELLYFIN_URL": "http://nas:8096"]) }
    for url in ["file:///tmp/key", "http://name:password@nas", "http://nas?api_key=secret", "http://nas/#fragment"] {
        #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: url, apiKey: "secret") }
    }
    #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: "http://nas", apiKey: #"se"cret"#) }
    #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: "http://nas", apiKey: "k", userID: "a/b") }
    let full = try ServerConfiguration(environment: [
        "JELLYFIN_URL": "http://nas:8096", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER_ID": "abc123",
        "PRIMETIME_CONFIG_DIR": "/config", "PRIMETIME_WEBHOOK_SECRET": "s",
    ])
    #expect(full.jellyfin?.userID == "abc123")
    #expect(full.databasePath == "/config/primetime.sqlite")
    #expect(full.webhookSecret == "s")
}

@Test func jellyfinUsesAuthHeaderAndPreservesBasePath() async throws {
    let config = try JellyfinConfiguration(url: "http://nas:8096/jellyfin/", apiKey: "test-secret")
    let client = JellyfinClient(configuration: config) { request in
        #expect(request.url?.absoluteString == "http://nas:8096/jellyfin/Library/VirtualFolders")
        #expect(request.value(forHTTPHeaderField: "Authorization") == #"MediaBrowser Token="test-secret""#)
        #expect(request.value(forHTTPHeaderField: "X-Emby-Token") == nil)
        #expect(request.url?.query == nil)
        return HTTPResult(status: 200, data: Data(#"[{"ItemId":"movies","Name":"Movies","CollectionType":"movies","Locations":["/media/Movies"]},{"ItemId":"videos","Name":"Home Videos","CollectionType":null}]"#.utf8))
    }
    let libraries = try await client.libraries()
    #expect(libraries == [ProviderLibrary(id: "movies", name: "Movies", kind: "movies", locations: ["/media/Movies"]),
                          ProviderLibrary(id: "videos", name: "Home Videos", kind: nil, locations: [])])
    #expect(client.streamURL(itemID: "abc") == nil) // Never expose the server API key.
    #expect(client.webURL(itemID: "abc").absoluteString == "http://nas:8096/jellyfin/web/#/details?id=abc")
}

@Test func jellyfinRejectsAuthenticationFailureAndMalformedData() async throws {
    let config = try JellyfinConfiguration(url: "https://nas", apiKey: "test-secret")
    let rejected = JellyfinClient(configuration: config) { _ in HTTPResult(status: 401, data: Data()) }
    await #expect(throws: JellyfinError.self) { try await rejected.libraries() }
    let malformed = JellyfinClient(configuration: config) { _ in HTTPResult(status: 200, data: Data("not JSON".utf8)) }
    await #expect(throws: DecodingError.self) { try await malformed.libraries() }
}

@Test func healthAndUnconfiguredJellyfin() async throws {
    let services = AppServices(provider: nil, db: try testDatabase())
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/health", method: .get) { response in
            #expect(response.status == .ok)
            let health = try JSONDecoder().decode(HealthResponse.self, from: Data(response.body.readableBytesView))
            #expect(health.status == "ok")
            #expect(health.sqliteVersion == "3.54.1")
            #expect(health.schemaVersion == migrations.count)
            #expect(!health.jellyfinConfigured)
        }
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .serviceUnavailable)
        }
        try await client.execute(uri: "/api/library/sync", method: .post) { response in
            #expect(response.status == .serviceUnavailable)
        }
    }
}

@Test func pingListsLibrariesAndSanitizesErrors() async throws {
    let config = try JellyfinConfiguration(url: "http://nas", apiKey: "test-secret")
    let provider = JellyfinClient(configuration: config) { _ in
        HTTPResult(status: 200, data: Data(#"[{"ItemId":"1","Name":"Movies","CollectionType":"movies"}]"#.utf8))
    }
    try await Application(router: makeRouter(services: AppServices(provider: provider, db: try testDatabase()))).test(.router) { client in
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .ok)
            let ping = try JSONDecoder().decode(PingResponse.self, from: Data(response.body.readableBytesView))
            #expect(ping.libraries.first?.name == "Movies")
        }
    }
    let failing = JellyfinClient(configuration: config) { _ in
        throw ConfigurationError("test-secret http://private-nas/media")
    }
    try await Application(router: makeRouter(services: AppServices(provider: failing, db: try testDatabase()))).test(.router) { client in
        for uri in ["/jellyfin/ping", "/api/library/test"] {
            try await client.execute(uri: uri, method: .get) { response in
                let body = String(buffer: response.body)
                #expect(!body.contains("test-secret"))
                #expect(!body.contains("private-nas"))
            }
        }
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .badGateway)
        }
    }
}

func testDatabase() throws -> Database {
    let db = try Database(path: ":memory:")
    try db.migrate()
    return db
}

@Test func setupTracksSuccessfulTVConnection() async throws {
    let services = AppServices(provider: nil, db: try testDatabase())
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/setup", method: .get) { response in
            #expect(String(buffer: response.body).contains("false"))
        }
        try await client.execute(uri: "/api/setup/tv-connected", method: .post) { response in
            #expect(response.status == .ok)
        }
        try await client.execute(uri: "/api/setup", method: .get) { response in
            #expect(String(buffer: response.body).contains("true"))
        }
    }
}
