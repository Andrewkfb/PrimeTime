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
    let tunerSocket: String?

    /// `loadSavedCredentials` also reads `credentials.json` from the config directory when the environment
    /// has no Jellyfin settings. The server passes true; it is opt-in so tests never read a real config directory.
    init(environment: [String: String] = ProcessInfo.processInfo.environment, loadSavedCredentials: Bool = false) throws {
        host = environment["PRIMETIME_HOST"] ?? "127.0.0.1"
        guard let port = Int(environment["PRIMETIME_PORT"] ?? "8090"), (1...65535).contains(port) else {
            throw ConfigurationError("PRIMETIME_PORT must be between 1 and 65535.")
        }
        self.port = port
        let socket = environment["PRIMETIME_TUNER_SOCKET"] ?? ""
        guard socket.isEmpty || (socket.hasPrefix("/") && socket.utf8.count < 104
                                 && !socket.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)) else {
            throw ConfigurationError("PRIMETIME_TUNER_SOCKET must be a short absolute socket path.")
        }
        tunerSocket = socket.isEmpty ? nil : socket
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
               (try? JellyfinConfiguration(url: saved.url, apiKey: saved.apiKey, userID: saved.userID, playbackToken: saved.playbackToken,
                                          personalAccount: saved.personalAccount)) != nil {
                // JELLYFIN_PLAYBACK_URL stays environment-only and applies on top; an invalid one is a real error.
                jellyfin = try JellyfinConfiguration(url: saved.url, apiKey: saved.apiKey, userID: saved.userID, playbackToken: saved.playbackToken,
                                                    playbackURL: environment["JELLYFIN_PLAYBACK_URL"], personalAccount: saved.personalAccount)
                jellyfinSource = .saved
            } else {
                jellyfin = nil
                jellyfinSource = .none
            }
        } else {
            jellyfin = try JellyfinConfiguration(url: url, apiKey: key, userID: environment["JELLYFIN_USER_ID"],
                                                playbackToken: environment["JELLYFIN_PLAYBACK_TOKEN"], playbackURL: environment["JELLYFIN_PLAYBACK_URL"],
                                                personalAccount: environment["JELLYFIN_PERSONAL_USER_ID"].map { .init(userID: $0) })
            jellyfinSource = .environment
        }
    }

    var databasePath: String { (configDirectory as NSString).appendingPathComponent("primetime.sqlite") }
}

struct JellyfinConfiguration: Sendable {
    let baseURL: URL
    let playbackBaseURL: URL
    let apiKey: String
    let playbackToken: String?
    /// The legacy playback viewer. Its token is validated against this ID.
    let userID: String?
    let personalAccount: SavedCredentials.PersonalAccount?
    var personalUserID: String? {
        if let personalAccount { return personalAccount.userID }
        return userID
    }

    init(url: String, apiKey: String, userID: String? = nil, playbackToken: String? = nil, playbackURL: String? = nil,
         personalAccount: SavedCredentials.PersonalAccount? = nil) throws {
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
        let playbackToken = playbackToken?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard playbackToken == nil || (playbackToken != apiKey && !(playbackToken ?? "").contains("\r") && !(playbackToken ?? "").contains("\n") && !(playbackToken ?? "").contains("\"")) else {
            throw ConfigurationError("JELLYFIN_PLAYBACK_TOKEN must be a separate non-admin user token.")
        }
        self.playbackToken = playbackToken?.isEmpty == false ? playbackToken : nil
        self.baseURL = baseURL
        if let playbackURL, !playbackURL.isEmpty {
            guard let c = URLComponents(string: playbackURL), ["http", "https"].contains(c.scheme?.lowercased() ?? ""),
                  let host = c.host, !host.isEmpty, c.user == nil, c.password == nil,
                  c.query == nil, c.fragment == nil, let clientURL = c.url else {
                throw ConfigurationError("JELLYFIN_PLAYBACK_URL must be an HTTP(S) base URL without credentials, query or fragment.")
            }
            self.playbackBaseURL = clientURL
        } else { self.playbackBaseURL = baseURL }
        self.apiKey = apiKey
        self.userID = userID.isEmpty ? nil : userID
        let personalID = personalAccount?.userID?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard personalID.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) else {
            throw ConfigurationError("JELLYFIN_PERSONAL_USER_ID must be a Jellyfin user ID.")
        }
        self.personalAccount = personalAccount.map {
            .init(userID: personalID.isEmpty ? nil : personalID, name: personalID.isEmpty ? nil : $0.name)
        }
    }
}

struct ConfigurationError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}
