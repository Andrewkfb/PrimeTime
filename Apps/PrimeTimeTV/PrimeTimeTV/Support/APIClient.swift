import Foundation
import PrimeTimeCore

enum APIError: LocalizedError {
    case status(Int, String?)
    case invalidAddress

    var errorDescription: String? {
        switch self {
        case .status(let code, let message): message ?? "PrimeTime returned HTTP \(code)."
        case .invalidAddress: "Enter the server's address, such as 192.168.1.20:8090."
        }
    }
}

/// The PrimeTime server's API. Media itself comes straight from Jellyfin through each airing's `streamURL`.
struct APIClient: Sendable {
    let base: URL

    private static let session: URLSession = {
        let configuration = URLSessionConfiguration.default
        configuration.timeoutIntervalForRequest = 8
        configuration.timeoutIntervalForResource = 20
        configuration.waitsForConnectivity = false
        return URLSession(configuration: configuration)
    }()

    private static let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return decoder
    }()

    /// Accepts "host", "host:port" or a full URL; the port defaults to 8090.
    static func serverURL(from text: String) -> URL? {
        var text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        while text.hasSuffix("/") { text.removeLast() }
        guard !text.isEmpty else { return nil }
        if !text.contains("://") { text = "http://" + text }
        guard var components = URLComponents(string: text), let scheme = components.scheme?.lowercased(),
              ["http", "https"].contains(scheme), let host = components.host, !host.isEmpty else { return nil }
        if components.port == nil, components.scheme == "http" { components.port = 8090 }
        components.path = ""
        components.query = nil
        return components.url
    }

    /// A server-relative path (images, logos) or an absolute URL.
    func url(_ path: String) -> URL? {
        if path.hasPrefix("http://") || path.hasPrefix("https://") { return URL(string: path) }
        return URL(string: path, relativeTo: base)?.absoluteURL
    }

    // MARK: Endpoints

    struct Health: Decodable { var status: String; var milestone: String }
    struct ConnectionTest: Decodable { var ok: Bool; var message: String?; var libraries: [MediaLibrary] }

    func recordConnection() async {
        _ = try? await data("POST", "api/setup/tv-connected", body: nil)
    }
    func health() async throws -> Health { try await get("health") }
    func jellyfinStatus() async throws -> ConnectionTest { try await get("api/library/test") }
    func channels() async throws -> ChannelList { try await get("api/channels") }
    func now(channelID: Int) async throws -> NowResponse { try await get("api/now", query: ["id": String(channelID)]) }
    func liveStream(channelID: Int) async throws -> URL {
        struct Stream: Decodable { var url: String }
        let stream: Stream = try await get("api/channels/\(channelID)/live/stream")
        guard let url = URL(string: stream.url) else { throw APIError.invalidAddress }
        return url
    }
    func settings() async throws -> AppleTVSettings { try await get("api/settings/appletv") }

    func save(_ settings: AppleTVSettings) async throws -> AppleTVSettings {
        try await send("PUT", "api/settings/appletv", body: settings)
    }

    /// Airings between two times for channel numbers `numbers` (inclusive).
    func guide(from: Date, to: Date, numbers: ClosedRange<Int>, raw: Bool = false) async throws -> GuideResponse {
        try await get("api/guide", query: [
            "from": String(Int(from.timeIntervalSince1970)), "to": String(Int(to.timeIntervalSince1970)),
            "numbers": "\(numbers.lowerBound)-\(numbers.upperBound)",
            "raw": raw ? "1" : "0",
        ])
    }

    func setFavorite(channelID: Int, _ favorite: Bool) async throws -> ChannelSummary {
        try await send("PUT", "api/channels/\(channelID)/favorite", body: FavoriteRequest(favorite: favorite))
    }

    func markPlayed(itemID: Int) async throws {
        _ = try await data("POST", "api/items/\(itemID)/played", body: nil)
    }

    func onDemandHome() async throws -> OnDemandHome { try await get("api/ondemand") }

    func onDemandDetail(_ item: OnDemandItem) async throws -> OnDemandDetail {
        try await get("api/ondemand/\(item.kind)/\(item.id)")
    }

    func onDemandFavorite(itemID: Int, favorite: Bool) async throws -> OnDemandItem {
        try await send("PUT", "api/ondemand/items/\(itemID)/favorite", body: FavoriteRequest(favorite: favorite))
    }

    func onDemandFavorite(container: OnDemandItem, favorite: Bool) async throws -> OnDemandItem {
        try await send("PUT", "api/ondemand/\(container.kind)/\(container.id)/favorite",
                       body: FavoriteRequest(favorite: favorite))
    }

    func onDemandPlayback(itemID: Int, event: OnDemandPlaybackEvent) async throws {
        _ = try await data("POST", "api/ondemand/items/\(itemID)/playback", body: try JSONEncoder().encode(event))
    }

    func setNumberedCourse(groupID: Int, numbered: Bool) async throws {
        _ = try await data("PUT", "api/ondemand/groups/\(groupID)/course",
                           body: try JSONEncoder().encode(NumberedCourse(numbered: numbered)))
    }

    private struct NumberedCourse: Encodable { var numbered: Bool }

    func report(_ problem: PlaybackProblemReport) async throws -> PlaybackProblemResult {
        try await send("POST", "api/playback/problems", body: problem)
    }

    // MARK: Requests

    private func get<T: Decodable>(_ path: String, query: [String: String] = [:]) async throws -> T {
        try Self.decoder.decode(T.self, from: try await data("GET", path, query: query, body: nil))
    }

    private func send<Body: Encodable, T: Decodable>(_ method: String, _ path: String, body: Body) async throws -> T {
        try Self.decoder.decode(T.self, from: try await data(method, path, body: try JSONEncoder().encode(body)))
    }

    private func data(_ method: String, _ path: String, query: [String: String] = [:], body: Data?) async throws -> Data {
        guard var components = URLComponents(url: base.appendingPathComponent(path), resolvingAgainstBaseURL: false) else {
            throw APIError.invalidAddress
        }
        if !query.isEmpty { components.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) } }
        guard let url = components.url else { throw APIError.invalidAddress }
        var request = URLRequest(url: url)
        request.httpMethod = method
        if path.hasSuffix("/live/stream") { request.timeoutInterval = 25 }
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await Self.session.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            // Hummingbird errors are {"error":{"message":"…"}}.
            let message = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])
                .flatMap { $0["error"] as? [String: Any] }?["message"] as? String
            throw APIError.status(status, message)
        }
        return data
    }
}
