import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird

struct LiveTVViewingStatus: ResponseCodable {
    enum AdapterState: String, Codable { case notConfigured, unreachable, reachable }

    var playbackCredential: String
    var adapter: AdapterState
    var tunerURL: String?
    var tunerCount: Int?
    var channelCount: Int?
    var sourceMode: SourceMode?
    var sourceAccess: TunerSourceAccess?

    enum SourceMode: String, Codable { case `private`, legacy }
}

/// Probes only the deployment-configured adapter's fixed discovery and lineup paths.
struct LiveTVAdapter: Sendable {
    private struct Discovery: Decodable {
        let ModelNumber: String
        let BaseURL: String
        let TunerCount: Int
    }

    private struct Channel: Decodable {
        let GuideNumber: String
        let GuideName: String
    }

    private struct SourceStatus: Decodable {
        let sourceMode: LiveTVViewingStatus.SourceMode
        let sourceAccess: TunerSourceAccess
    }

    let baseURL: URL
    var transport: JellyfinClient.Transport = Self.network

    static func origin(_ value: String) -> URL? {
        guard var parts = URLComponents(string: value),
              ["http", "https"].contains(parts.scheme?.lowercased() ?? ""),
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/",
              parts.port.map({ (1...65535).contains($0) }) ?? true else { return nil }
        parts.path = ""
        return parts.url
    }

    private static let network: JellyfinClient.Transport = { request in
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 2
        config.timeoutIntervalForResource = 3
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (data, response) = try await session.data(for: request)
        return HTTPResult(status: (response as? HTTPURLResponse)?.statusCode ?? 0, data: data)
    }

    func status(playbackCredential: String) async -> LiveTVViewingStatus {
        async let lineup = read([Channel].self, path: "lineup.json")
        async let source = read(SourceStatus.self, path: "source-status")
        let discovery = await read(Discovery.self, path: "discover.json")
        guard let discovery, discovery.ModelNumber == "HDHR-PrimeTime" else {
            return .init(playbackCredential: playbackCredential, adapter: .unreachable)
        }
        let sourceStatus = await source
        return .init(playbackCredential: playbackCredential, adapter: .reachable,
                     tunerURL: Self.origin(discovery.BaseURL)?.absoluteString,
                     tunerCount: (1...4).contains(discovery.TunerCount) ? discovery.TunerCount : nil,
                     channelCount: await lineup?.count, sourceMode: sourceStatus?.sourceMode, sourceAccess: sourceStatus?.sourceAccess)
    }

    private func read<Value: Decodable & Sendable>(_ type: Value.Type, path: String) async -> Value? {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        guard let result = try? await transport(request), result.status == 200, result.data.count <= 1_000_000 else { return nil }
        return try? JSONDecoder().decode(type, from: result.data)
    }
}

func addLiveTVViewingRoute(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    api.get("setup/jellyfin-live-tv") { _, _ -> LiveTVViewingStatus in
        let playback = services.usesPrivateTuner ? "not required"
            : (services.provider as? JellyfinClient)?.playbackCredentialState() ?? "not configured"
        guard let adapter = services.liveTVAdapter else {
            return .init(playbackCredential: playback, adapter: .notConfigured)
        }
        return await adapter.status(playbackCredential: playback)
    }
}
