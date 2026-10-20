import Foundation

struct ServerConfiguration: Sendable {
    let host: String
    let port: Int
    let jellyfin: JellyfinConfiguration?

    init(environment: [String: String] = ProcessInfo.processInfo.environment) throws {
        host = environment["PRIMETIME_HOST"] ?? "127.0.0.1"
        guard let port = Int(environment["PRIMETIME_PORT"] ?? "8090"), (1...65535).contains(port) else {
            throw ConfigurationError("PRIMETIME_PORT must be between 1 and 65535.")
        }
        self.port = port
        let url = environment["JELLYFIN_URL"] ?? ""
        let key = environment["JELLYFIN_API_KEY"] ?? ""
        if url.isEmpty && key.isEmpty {
            jellyfin = nil
        } else {
            jellyfin = try JellyfinConfiguration(url: url, apiKey: key)
        }
    }
}

struct JellyfinConfiguration: Sendable {
    let baseURL: URL
    let apiKey: String

    init(url: String, apiKey: String) throws {
        guard let components = URLComponents(string: url),
              ["http", "https"].contains(components.scheme?.lowercased() ?? ""),
              let host = components.host, !host.isEmpty,
              components.user == nil, components.password == nil,
              components.query == nil, components.fragment == nil,
              let baseURL = components.url,
              !apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              !apiKey.contains("\r"), !apiKey.contains("\n"), !apiKey.contains("\"") else {
            throw ConfigurationError("Set both JELLYFIN_URL (an HTTP(S) base URL) and JELLYFIN_API_KEY.")
        }
        self.baseURL = baseURL
        self.apiKey = apiKey
    }
}

struct ConfigurationError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}
