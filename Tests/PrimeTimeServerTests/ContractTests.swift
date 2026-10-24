import Foundation
import Hummingbird
import HummingbirdTesting
import Testing
@testable import PrimeTimeServer
import PrimeTimeCore

/// Route responses are frozen once and consumed by both Swift and the Android JVM tests.
@Test func tvClientGoldenContractsMatchActualRoutes() async throws {
    let db = try Database(path: ":memory:")
    try db.migrate()
    try db.run("INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks, position_ticks, favorite) VALUES (100, 'contract-movie', 'movie', 'Contract Movie', 'Contract Movie', '2000-01-01T00:00:00Z', 36000000000, 300000000, 1)")
    let creator = try LiveCreator(url: "https://www.twitch.tv/contract_test")
    let channel = try ChannelStore(db: db).create(ChannelDraft(name: "Contract Channel", number: 101, liveCreator: creator), now: "2000-01-01T00:00:00Z")
    // Broad deterministic bounds keep /now independent of the day this test is run.
    try db.run("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) VALUES (1, ?, 946684800, 4102444800, 100, 0)", channel)
    let services = AppServices(provider: nil, db: db)
    let fixtures = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Contracts")
    let update = ProcessInfo.processInfo.environment["PRIMETIME_UPDATE_CONTRACTS"] == "1"
    let routes = [
        ("channels", "/api/channels"),
        ("guide", "/api/guide?from=1800000000&to=1800003600&raw=1"),
        ("now", "/api/now?id=\(channel)"),
        ("settings", "/api/settings/appletv"),
        ("ondemand", "/api/ondemand"),
        ("detail", "/api/ondemand/movie/100"),
        ("live-status", "/api/channels/\(channel)/live"),
    ]
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        for (name, route) in routes {
            try await client.execute(uri: route, method: .get) { response in
                #expect(response.status == .ok)
                let data = Data(response.body.readableBytesView)
                let actual = try #require(JSONSerialization.jsonObject(with: data) as? NSDictionary)
                let file = fixtures.appendingPathComponent("\(name).json")
                if update {
                    try FileManager.default.createDirectory(at: fixtures, withIntermediateDirectories: true)
                    try (JSONSerialization.data(withJSONObject: actual, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) + Data([10])).write(to: file)
                }
                let expected = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? NSDictionary)
                #expect(actual == expected, "TV contract changed: \(name). Review both client models before updating fixtures.")
            }
        }
    }
}
