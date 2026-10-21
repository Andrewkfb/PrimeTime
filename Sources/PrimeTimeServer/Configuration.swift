import Foundation

struct ServerConfiguration: Sendable {
    let host: String
    let port: Int
    let jellyfin: JellyfinConfiguration?
    /// Holds primetime.sqlite and, later, uploaded logos. `/config` in the container.
    let configDirectory: String
    /// The web admin's static files.
    let publicDirectory: String
    /// Shared secret the Jellyfin Webhook plugin sends in `X-PrimeTime-Secret`. Unset disables the hook.
    let webhookSecret: String?
    /// Optional fanart.tv personal API key, for channel logo suggestions.
    let fanartKey: String?

    init(environment: [String: String] = ProcessInfo.processInfo.environment) throws {
        host = environment["PRIMETIME_HOST"] ?? "127.0.0.1"
        guard let port = Int(environment["PRIMETIME_PORT"] ?? "8090"), (1...65535).contains(port) else {
            throw ConfigurationError("PRIMETIME_PORT must be between 1 and 65535.")
        }
        self.port = port
        configDirectory = environment["PRIMETIME_CONFIG_DIR"].flatMap { $0.isEmpty ? nil : $0 } ?? "data"
        publicDirectory = environment["PRIMETIME_PUBLIC_DIR"].flatMap { $0.isEmpty ? nil : $0 } ?? "Public"
        let secret = environment["PRIMETIME_WEBHOOK_SECRET"] ?? ""
        webhookSecret = secret.isEmpty ? nil : secret
        let fanart = environment["FANART_API_KEY"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        fanartKey = fanart.isEmpty ? nil : fanart
        let url = environment["JELLYFIN_URL"] ?? ""
        let key = environment["JELLYFIN_API_KEY"] ?? ""
        if url.isEmpty && key.isEmpty {
            jellyfin = nil
        } else {
            jellyfin = try JellyfinConfiguration(url: url, apiKey: key, userID: environment["JELLYFIN_USER_ID"])
        }
    }

    var databasePath: String { (configDirectory as NSString).appendingPathComponent("primetime.sqlite") }
}

struct JellyfinConfiguration: Sendable {
    let baseURL: URL
    let apiKey: String
    /// The user whose watch state and favorites PrimeTime reads. Optional when Jellyfin has one user.
    let userID: String?

    init(url: String, apiKey: String, userID: String? = nil) throws {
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
        let userID = userID?.trimmingCharacters(in: .whitespaces) ?? ""
        guard userID.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) else {
            throw ConfigurationError("JELLYFIN_USER_ID must be a Jellyfin user ID.")
        }
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.userID = userID.isEmpty ? nil : userID
    }
}

struct ConfigurationError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}
