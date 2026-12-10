import Foundation

/// Where the Jellyfin connection came from. Environment variables always win over saved credentials.
enum JellyfinSource: String, Sendable { case environment, saved, none }

struct ServerConfiguration: Sendable {
    let host: String
    let port: Int
    let jellyfin: JellyfinConfiguration?
    let jellyfinSource: JellyfinSource
    /// Holds primetime.sqlite and, later, uploaded logos. `/config` in the container.
    let configDirectory: String
    /// The web admin's static files.
    let publicDirectory: String
    /// Shared secret the Jellyfin Webhook plugin sends in `X-PrimeTime-Secret`. Unset disables the hook.
    let webhookSecret: String?
    /// Optional fanart.tv personal API key, for channel logo suggestions.
    let fanartKey: String?
    let liveTVAdapterURL: URL?
    /// Unix socket shared exclusively with the tuner container.
    let tunerSocket: String

    /// `loadSavedCredentials` also reads `credentials.json` from the config directory when the environment
    /// has no Jellyfin settings. The server passes true; it is opt-in so tests never read a real config directory.
    init(environment: [String: String] = ProcessInfo.processInfo.environment, loadSavedCredentials: Bool = false) throws {
        host = environment["PRIMETIME_HOST"] ?? "127.0.0.1"
        guard let port = Int(environment["PRIMETIME_PORT"] ?? "8090"), (1...65535).contains(port) else {
            throw ConfigurationError("PRIMETIME_PORT must be between 1 and 65535.")
        }
        self.port = port
        let socket = environment["PRIMETIME_TUNER_SOCKET"] ?? "/run/primetime-tuner/source.sock"
        guard socket.hasPrefix("/"), socket.utf8.count < 104,
              !socket.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else {
            throw ConfigurationError("PRIMETIME_TUNER_SOCKET must be a short absolute socket path.")
        }
        tunerSocket = socket
        configDirectory = environment["PRIMETIME_CONFIG_DIR"].flatMap { $0.isEmpty ? nil : $0 } ?? "data"
        publicDirectory = environment["PRIMETIME_PUBLIC_DIR"].flatMap { $0.isEmpty ? nil : $0 } ?? "Public"
        let secret = environment["PRIMETIME_WEBHOOK_SECRET"] ?? ""
        webhookSecret = secret.isEmpty ? nil : secret
        let fanart = environment["FANART_API_KEY"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        fanartKey = fanart.isEmpty ? nil : fanart
        if let adapter = environment["PRIMETIME_LIVETV_ADAPTER_URL"], !adapter.isEmpty {
            guard let origin = LiveTVAdapter.origin(adapter) else {
                throw ConfigurationError("PRIMETIME_LIVETV_ADAPTER_URL must be an HTTP(S) origin.")
            }
            liveTVAdapterURL = origin
        } else {
            liveTVAdapterURL = nil
        }
        let url = environment["JELLYFIN_URL"] ?? ""
        let key = environment["JELLYFIN_API_KEY"] ?? ""
        if url.isEmpty && key.isEmpty {
            // A saved file that is missing, corrupt or no longer valid simply means "not connected".
            if loadSavedCredentials, let saved = CredentialStore(directory: configDirectory).load(),
               let configured = try? saved.configuration() {
                jellyfin = configured
                jellyfinSource = .saved
            } else {
                jellyfin = nil
                jellyfinSource = .none
            }
        } else {
            let previousUserID = environment["JELLYFIN_USER_ID"]
            let selection = environment["JELLYFIN_PERSONAL_USER_ID"] ?? previousUserID
            jellyfin = try JellyfinConfiguration(url: url, apiKey: key,
                                                personalAccount: selection.map { .init(userID: $0) },
                                                previousUserID: previousUserID)
            jellyfinSource = .environment
        }
    }

    var databasePath: String { (configDirectory as NSString).appendingPathComponent("primetime.sqlite") }
}

struct JellyfinConfiguration: Sendable {
    let baseURL: URL
    let apiKey: String
    let personalAccount: SavedCredentials.PersonalAccount?
    let inheritsPersonalData: Bool
    var personalUserID: String? { personalAccount?.userID }

    init(url: String, apiKey: String, personalAccount: SavedCredentials.PersonalAccount? = nil,
         previousUserID: String? = nil) throws {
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
        let personalID = personalAccount?.userID?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard personalID.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) else {
            throw ConfigurationError("JELLYFIN_PERSONAL_USER_ID must be a Jellyfin user ID.")
        }
        self.baseURL = baseURL
        self.apiKey = apiKey
        self.inheritsPersonalData = !personalID.isEmpty && previousUserID.map {
            sameJellyfinID($0.trimmingCharacters(in: .whitespacesAndNewlines), personalID)
        } == true
        self.personalAccount = personalAccount.map {
            .init(userID: personalID.isEmpty ? nil : personalID, name: personalID.isEmpty ? nil : $0.name)
        }
    }
}

struct ConfigurationError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}
