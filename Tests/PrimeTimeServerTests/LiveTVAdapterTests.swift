import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird
import HummingbirdTesting
import Testing
@testable import PrimeTimeServer

@Test func liveTVAdapterStatusUsesFixedPathsAndExposesOnlySetupData() async throws {
    let base = try #require(URL(string: "http://tuner.internal:8091"))
    var services = AppServices(provider: nil, db: try testDatabase())
    services.liveTVAdapter = LiveTVAdapter(baseURL: base) { request in
        #expect(request.url?.host == "tuner.internal")
        #expect(request.url?.query == nil)
        #expect(request.value(forHTTPHeaderField: "Authorization") == nil)
        #expect(request.value(forHTTPHeaderField: "Cookie") == nil)
        switch request.url?.path {
        case "/discover.json":
            return HTTPResult(status: 200, data: Data(#"{"ModelNumber":"HDHR-PrimeTime","BaseURL":"http://nas:8091/","TunerCount":2}"#.utf8))
        case "/lineup.json":
            return HTTPResult(status: 200, data: Data(#"[{"GuideNumber":"101","GuideName":"Channel","URL":"http://source/stream?api_key=ignored"}]"#.utf8))
        case "/source-status":
            return HTTPResult(status: 200, data: Data(#"{"sourceMode":"private","sourceAccess":"missing"}"#.utf8))
        default:
            Issue.record("Unexpected adapter probe path")
            return HTTPResult(status: 404, data: Data())
        }
    }
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/api/setup/jellyfin-live-tv?url=http://other.test", method: .get) { response in
            #expect(response.status == .ok)
            let body = String(buffer: response.body)
            let status = try JSONDecoder().decode(LiveTVViewingStatus.self, from: Data(body.utf8))
            #expect(status.playbackCredential == "not configured")
            #expect(status.adapter == .reachable)
            #expect(status.tunerURL == "http://nas:8091")
            #expect(status.tunerCount == 2)
            #expect(status.channelCount == 1)
            #expect(status.sourceMode == .private && status.sourceAccess == .missing)
            #expect(!body.contains("ignored"))
        }
    }
}

@Test func liveTVAdapterStatusDistinguishesDiscoveryFromLineupAndFiltersAdvertisedURLs() async throws {
    let base = try #require(URL(string: "http://tuner.internal:8091"))
    let partial = LiveTVAdapter(baseURL: base) { request in
        if request.url?.path == "/discover.json" {
            return HTTPResult(status: 200, data: Data(#"{"ModelNumber":"HDHR-PrimeTime","BaseURL":"http://name:password@nas:8091","TunerCount":1}"#.utf8))
        }
        return HTTPResult(status: 503, data: Data())
    }
    let status = await partial.status(playbackCredential: "missing")
    #expect(status.adapter == .reachable)
    #expect(status.tunerCount == 1)
    #expect(status.tunerURL == nil)
    #expect(status.channelCount == nil)

    let unavailable = LiveTVAdapter(baseURL: base) { _ in HTTPResult(status: 302, data: Data()) }
    #expect(await unavailable.status(playbackCredential: "missing").adapter == .unreachable)
}

@Test func liveTVAdapterConfigurationRequiresAnOriginAndIsOptional() throws {
    #expect(try ServerConfiguration(environment: [:]).liveTVAdapterURL == nil)
    let configured = try ServerConfiguration(environment: ["PRIMETIME_LIVETV_ADAPTER_URL": "http://adapter:8091/"])
    #expect(configured.liveTVAdapterURL?.absoluteString == "http://adapter:8091")
    for invalid in ["file:///tmp/adapter", "http://nas:8091/discover.json", "http://nas:8091?token=secret"] {
        #expect(throws: ConfigurationError.self) {
            try ServerConfiguration(environment: ["PRIMETIME_LIVETV_ADAPTER_URL": invalid])
        }
    }
}
