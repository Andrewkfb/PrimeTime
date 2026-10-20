import Foundation
import Hummingbird
import HummingbirdTesting
import PrimeTimeCore
import Testing
@testable import PrimeTimeServer

@Test func configurationWithoutJellyfinAndInvalidValues() throws {
    let config = try ServerConfiguration(environment: [:])
    #expect(config.jellyfin == nil)
    #expect(config.host == "127.0.0.1")
    #expect(throws: ConfigurationError.self) { try ServerConfiguration(environment: ["PRIMETIME_PORT": "0"]) }
    #expect(throws: ConfigurationError.self) { try ServerConfiguration(environment: ["JELLYFIN_URL": "http://nas:8096"]) }
    for url in ["file:///tmp/key", "http://name:password@nas", "http://nas?api_key=secret", "http://nas/#fragment"] {
        #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: url, apiKey: "secret") }
    }
    #expect(throws: ConfigurationError.self) { try JellyfinConfiguration(url: "http://nas", apiKey: #"se"cret"#) }
}

@Test func jellyfinUsesAuthHeaderAndPreservesBasePath() async throws {
    let config = try JellyfinConfiguration(url: "http://nas:8096/jellyfin/", apiKey: "test-secret")
    let client = JellyfinClient(configuration: config) { request in
        #expect(request.url?.absoluteString == "http://nas:8096/jellyfin/Library/VirtualFolders")
        #expect(request.value(forHTTPHeaderField: "Authorization") == #"MediaBrowser Token="test-secret""#)
        #expect(request.value(forHTTPHeaderField: "X-Emby-Token") == nil)
        #expect(request.url?.query == nil)
        return (Data(#"[{"ItemId":"movies","Name":"Movies","CollectionType":"movies"},{"ItemId":"videos","Name":"Home Videos","CollectionType":null}]"#.utf8), 200)
    }
    let libraries = try await client.libraries()
    #expect(libraries == [MediaLibrary(id: "movies", name: "Movies", kind: "movies"),
                          MediaLibrary(id: "videos", name: "Home Videos", kind: nil)])
}

@Test func jellyfinRejectsAuthenticationFailureAndMalformedData() async throws {
    let config = try JellyfinConfiguration(url: "https://nas", apiKey: "test-secret")
    let rejected = JellyfinClient(configuration: config) { _ in (Data(), 401) }
    await #expect(throws: JellyfinError.self) { try await rejected.libraries() }
    let malformed = JellyfinClient(configuration: config) { _ in (Data("not JSON".utf8), 200) }
    await #expect(throws: DecodingError.self) { try await malformed.libraries() }
}

@Test func healthAndUnconfiguredJellyfin() async throws {
    let app = Application(router: makeRouter(provider: nil))
    try await app.test(.router) { client in
        try await client.execute(uri: "/health", method: .get) { response in
            #expect(response.status == .ok)
            let health = try JSONDecoder().decode(HealthResponse.self, from: Data(response.body.readableBytesView))
            #expect(health.status == "ok")
            #expect(health.sqliteVersion == "3.54.1")
            #expect(!health.jellyfinConfigured)
        }
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .serviceUnavailable)
        }
    }
}

@Test func pingListsLibrariesAndSanitizesErrors() async throws {
    let config = try JellyfinConfiguration(url: "http://nas", apiKey: "test-secret")
    let provider = JellyfinClient(configuration: config) { _ in
        (Data(#"[{"ItemId":"1","Name":"Movies","CollectionType":"movies"}]"#.utf8), 200)
    }
    try await Application(router: makeRouter(provider: provider)).test(.router) { client in
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .ok)
            let ping = try JSONDecoder().decode(PingResponse.self, from: Data(response.body.readableBytesView))
            #expect(ping.libraries.first?.name == "Movies")
        }
    }
    let failing = JellyfinClient(configuration: config) { _ in
        throw ConfigurationError("test-secret http://private-nas/media")
    }
    try await Application(router: makeRouter(provider: failing)).test(.router) { client in
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .badGateway)
            let body = String(buffer: response.body)
            #expect(!body.contains("test-secret"))
            #expect(!body.contains("private-nas"))
        }
    }
}
