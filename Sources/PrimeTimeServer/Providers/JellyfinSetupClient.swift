import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import Hummingbird

struct SetupAccount: Sendable {
    var token: String
    var userID: String
    var name: String
    var isAdministrator: Bool
}

struct SetupUser: Sendable, Equatable {
    var id: String
    var name: String
    var isAdministrator: Bool
    var isDisabled: Bool
}

/// The calls the web admin's "connect Jellyfin" flow makes: sign in, create an API key, list users.
/// Failures become `HTTPError`s with fixed human messages; URLs, keys, tokens and upstream bodies are
/// never included.
struct JellyfinSetupClient: Sendable {
    static let unreachable = "Couldn't reach Jellyfin at that address."
    static let unexpected = "Jellyfin sent a response PrimeTime didn't understand. Check the address."
    static let defaultTransport: JellyfinClient.Transport = JellyfinClient.defaultTransport()

    let baseURL: URL
    let transport: JellyfinClient.Transport

    init(baseURL: URL, transport: JellyfinClient.Transport? = nil) {
        self.baseURL = baseURL
        self.transport = transport ?? Self.defaultTransport
    }

    private func url(_ path: String, query: [URLQueryItem] = []) -> URL {
        let base = baseURL.appendingPathComponent(path)
        guard !query.isEmpty, var components = URLComponents(url: base, resolvingAgainstBaseURL: false) else { return base }
        components.queryItems = query
        return components.url ?? base
    }

    private func send(_ method: String, _ path: String, query: [URLQueryItem] = [], authorization: String,
                      body: [String: String]? = nil) async throws -> HTTPResult {
        var request = URLRequest(url: url(path, query: query))
        request.httpMethod = method
        request.setValue(authorization, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        do { return try await transport(request) } catch { throw HTTPError(.badRequest, message: Self.unreachable) }
    }

    private static func tokenHeader(_ token: String) -> String { "MediaBrowser Token=\"\(token)\"" }
    private static let clientHeader = "MediaBrowser Client=\"PrimeTime\", Device=\"PrimeTime Server\", DeviceId=\"primetime-server\", Version=\"0.5\""

    private func decode<T: Decodable>(_ type: T.Type, _ result: HTTPResult) throws -> T {
        guard let value = try? JSONDecoder().decode(type, from: result.data) else {
            throw HTTPError(.badRequest, message: Self.unexpected)
        }
        return value
    }

    // MARK: Sign in

    private struct AuthResponse: Decodable {
        struct User: Decodable {
            struct Policy: Decodable { var IsAdministrator: Bool? }
            var Id: String; var Name: String?; var Policy: Policy?
        }
        var AccessToken: String; var User: User
    }

    /// Signs in as `username`. The password is only sent to Jellyfin.
    func authenticate(username: String, password: String, rejected: String) async throws -> SetupAccount {
        let result = try await send("POST", "Users/AuthenticateByName", authorization: Self.clientHeader,
                                    body: ["Username": username, "Pw": password])
        switch result.status {
        case 200:
            let response = try decode(AuthResponse.self, result)
            guard !response.AccessToken.isEmpty else { throw HTTPError(.badRequest, message: Self.unexpected) }
            return SetupAccount(token: response.AccessToken, userID: response.User.Id,
                                name: response.User.Name ?? username,
                                isAdministrator: response.User.Policy?.IsAdministrator ?? false)
        case 400, 401, 403:
            throw HTTPError(.unauthorized, message: rejected)
        default:
            throw HTTPError(.badRequest, message: Self.unexpected)
        }
    }

    /// Ends the sign-in session. Best effort: the account's password is already gone either way.
    func logout(token: String) async {
        _ = try? await send("POST", "Sessions/Logout", authorization: Self.clientHeader + ", Token=\"\(token)\"")
    }

    // MARK: API keys

    private struct KeyList: Decodable {
        struct Key: Decodable { var AccessToken: String?; var AppName: String? }
        var Items: [Key]
    }

    private func keys(adminToken: String) async throws -> [KeyList.Key] {
        let result = try await send("GET", "Auth/Keys", authorization: Self.tokenHeader(adminToken))
        switch result.status {
        case 200: return try decode(KeyList.self, result).Items
        case 401, 403: throw HTTPError(.forbidden, message: "That account isn't a Jellyfin administrator.")
        default: throw HTTPError(.badRequest, message: Self.unexpected)
        }
    }

    /// Creates an API key for PrimeTime and returns it: the key that wasn't in the list before.
    func createAPIKey(adminToken: String) async throws -> String {
        let existing = Set(try await keys(adminToken: adminToken).compactMap(\.AccessToken))
        let created = try await send("POST", "Auth/Keys", query: [URLQueryItem(name: "app", value: "PrimeTime")],
                                     authorization: Self.tokenHeader(adminToken))
        guard (200...299).contains(created.status) else {
            if created.status == 401 || created.status == 403 {
                throw HTTPError(.forbidden, message: "That account isn't a Jellyfin administrator.")
            }
            throw HTTPError(.badRequest, message: Self.unexpected)
        }
        let added = try await keys(adminToken: adminToken).filter { $0.AccessToken.map { !existing.contains($0) } ?? false }
        guard let key = (added.first { $0.AppName == "PrimeTime" } ?? added.first)?.AccessToken else {
            throw HTTPError(.badRequest, message: "Jellyfin didn't create an API key. Try again or paste one instead.")
        }
        return key
    }

    /// Cheap authenticated, administrator-only call: succeeds only for a working admin API key.
    func validate(apiKey: String) async throws {
        let result = try await send("GET", "System/Info", authorization: Self.tokenHeader(apiKey))
        switch result.status {
        case 200...299: return
        case 401, 403: throw HTTPError(.unauthorized, message: "Jellyfin rejected that API key.")
        default: throw HTTPError(.badRequest, message: Self.unexpected)
        }
    }

    // MARK: Users

    private struct UserRecord: Decodable {
        struct Policy: Decodable { var IsAdministrator: Bool?; var IsDisabled: Bool? }
        var Id: String; var Name: String?; var Policy: Policy?
    }

    func users(apiKey: String) async throws -> [SetupUser] {
        let result = try await send("GET", "Users", authorization: Self.tokenHeader(apiKey))
        switch result.status {
        case 200:
            return try decode([UserRecord].self, result).map {
                SetupUser(id: $0.Id, name: $0.Name ?? "", isAdministrator: $0.Policy?.IsAdministrator ?? false,
                          isDisabled: $0.Policy?.IsDisabled ?? false)
            }
        case 401, 403: throw HTTPError(.unauthorized, message: "Jellyfin rejected the saved API key. Connect Jellyfin again.")
        default: throw HTTPError(.badRequest, message: Self.unexpected)
        }
    }

    /// Display name for one user id, or nil if anything goes wrong.
    func userName(id: String, apiKey: String) async -> String? {
        guard let result = try? await send("GET", "Users/\(id)", authorization: Self.tokenHeader(apiKey)),
              result.status == 200 else { return nil }
        return (try? JSONDecoder().decode(UserRecord.self, from: result.data))?.Name
    }
}

/// Jellyfin writes ids with or without dashes and in either case.
func sameJellyfinID(_ a: String, _ b: String) -> Bool {
    func normalize(_ id: String) -> String { id.replacingOccurrences(of: "-", with: "").lowercased() }
    return normalize(a) == normalize(b)
}
