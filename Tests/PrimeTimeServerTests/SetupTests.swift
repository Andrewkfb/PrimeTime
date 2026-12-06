import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import HTTPTypes
import Hummingbird
import HummingbirdTesting
import Testing
@testable import PrimeTimeServer

// MARK: Fixtures

private func scratchDirectory() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("setup-\(UUID())")
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private let setupHeaders: HTTPFields = [HTTPField.Name("X-PrimeTime-Setup")!: "1"]

/// A tiny in-memory Jellyfin: two users (one admin), API keys, and sign-in. Records every call.
private final class FakeJellyfin: @unchecked Sendable {
    struct Call: Equatable { var method: String; var path: String; var authorization: String?; var body: String }
    private let lock = NSLock()
    private var calls: [Call] = []
    private var keys: [(token: String, app: String)] = [("old-key", "Other")]
    private var sessions: [String: (id: String, admin: Bool)] = [:]
    private var counter = 0
    /// When set, signing in as "kid" reports this user id instead of the real one.
    var idReportedForKid: String?
    /// Make the "kid" account an administrator when signing in (races with an admin change).
    var kidIsAdministrator = false

    let adminID = "aaaa1111", kidID = "bbbb2222"

    var transport: JellyfinClient.Transport { { [self] request in respond(request) } }
    var recorded: [Call] { lock.lock(); defer { lock.unlock() }; return calls }
    func paths(_ method: String) -> [String] { recorded.filter { $0.method == method }.map(\.path) }
    var createdKey: String? { lock.lock(); defer { lock.unlock() }; return keys.last { $0.app == "PrimeTime" }?.token }

    private func json(_ status: Int, _ object: Any? = nil) -> HTTPResult {
        HTTPResult(status: status, data: object.flatMap { try? JSONSerialization.data(withJSONObject: $0) } ?? Data())
    }

    private func respond(_ request: URLRequest) -> HTTPResult {
        lock.lock(); defer { lock.unlock() }
        let path = request.url?.path ?? "", method = request.httpMethod ?? "GET"
        let body = request.httpBody.map { String(decoding: $0, as: UTF8.self) } ?? ""
        let authorization = request.value(forHTTPHeaderField: "Authorization")
        calls.append(Call(method: method, path: path + (request.url?.query.map { "?" + $0 } ?? ""), authorization: authorization, body: body))
        var token: String?
        if let range = authorization?.range(of: "Token=\"") {
            token = String(authorization![range.upperBound...].prefix { $0 != "\"" })
        }
        let isAdmin = token.map { t in keys.contains { $0.token == t } || sessions[t]?.admin == true } ?? false
        switch (method, path) {
        case ("POST", "/Users/AuthenticateByName"):
            let fields = (try? JSONSerialization.jsonObject(with: request.httpBody ?? Data())) as? [String: String] ?? [:]
            let accounts = ["admin": ("adminpw", adminID, true), "kid": ("kidpw", kidID, kidIsAdministrator)]
            guard let name = fields["Username"], let account = accounts[name], account.0 == fields["Pw"] else { return json(401) }
            counter += 1
            let access = "session-\(counter)"
            sessions[access] = (account.1, account.2)
            let reported = name == "kid" ? (idReportedForKid ?? account.1) : account.1
            return json(200, ["AccessToken": access, "User": ["Id": reported, "Name": name, "Policy": ["IsAdministrator": account.2]]])
        case ("POST", "/Sessions/Logout"):
            if let token { sessions[token] = nil }
            return json(204)
        case ("GET", "/Auth/Keys"):
            guard isAdmin else { return json(403) }
            return json(200, ["Items": keys.map { ["AccessToken": $0.token, "AppName": $0.app] }])
        case ("POST", "/Auth/Keys"):
            guard isAdmin else { return json(403) }
            counter += 1
            keys.append(("new-key-\(counter)", "PrimeTime"))
            return json(204)
        case ("GET", "/System/Info"):
            return isAdmin ? json(200, ["Version": "10.10.0"]) : json(401)
        case ("GET", "/Users"):
            guard isAdmin else { return json(401) }
            return json(200, [["Id": adminID, "Name": "admin", "Policy": ["IsAdministrator": true]],
                              ["Id": kidID, "Name": "kid", "Policy": ["IsAdministrator": false]],
                              ["Id": "cccc3333", "Name": "off", "Policy": ["IsAdministrator": false, "IsDisabled": true]]])
        case ("GET", "/Users/\(kidID)"):
            return isAdmin ? json(200, ["Id": kidID, "Name": "kid"]) : json(401)
        case ("GET", "/Library/VirtualFolders"):
            return isAdmin ? json(200, [["ItemId": "library", "Name": "Movies", "CollectionType": "movies", "Locations": ["/media"]]]) : json(401)
        case ("GET", "/Items"):
            guard isAdmin else { return json(401) }
            let parameters = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
            let library = parameters.contains { $0.name == "parentId" && $0.value == "library" }
            let userID = parameters.first { $0.name == "userId" }?.value
            let movies: [[String: Any]] = [["Id": "movie", "Name": "Example", "Type": "Movie",
                                           "Path": "/media/example.mp4", "RunTimeTicks": 600_000_000,
                                           "UserData": ["IsFavorite": true, "Played": userID == kidID]]]
            return json(200, ["Items": library ? movies : [], "TotalRecordCount": library ? 1 : 0])
        default:
            return json(404)
        }
    }
}

private final class ReloadCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var value = 0
    var count: Int { lock.lock(); defer { lock.unlock() }; return value }
    func hit() { lock.lock(); value += 1; lock.unlock() }
    func waitForReload() async -> Bool {
        for _ in 0..<200 { if count > 0 { return true }; try? await Task.sleep(for: .milliseconds(10)) }
        return false
    }
}

private struct SetupFixture {
    var root: URL
    var store: CredentialStore
    var jellyfin = FakeJellyfin()
    var reloads = ReloadCounter()
    var services: AppServices

    /// `saved` makes the services look as if they were started from those credentials.
    init(saved: SavedCredentials? = nil, source: JellyfinSource? = nil) throws {
        root = try scratchDirectory()
        store = CredentialStore(directory: root.path)
        if let saved { try store.save(saved) }
        let source = source ?? (saved == nil ? .none : .saved)
        var provider: JellyfinClient?
        if let saved {
            let configuration = try JellyfinConfiguration(url: saved.url, apiKey: saved.apiKey, userID: saved.userID,
                                                          playbackToken: saved.playbackToken, personalAccount: saved.personalAccount)
            provider = JellyfinClient(configuration: configuration, source: source, transport: jellyfin.transport)
        }
        services = AppServices(provider: provider, db: try testDatabase(), configDirectory: root.path)
        services.credentials = store
        services.jellyfinSource = source
        services.setupTransport = jellyfin.transport
        services.reloadDelay = .milliseconds(1)
        let reloads = reloads
        services.reload = { reloads.hit() }
    }

    func cleanup() { try? FileManager.default.removeItem(at: root) }

    func run(_ body: @escaping @Sendable (any TestClientProtocol) async throws -> Void) async throws {
        try await Application(router: makeRouter(services: services)).test(.router, body)
    }
}

private let connected = SavedCredentials(url: "http://nas:8096", apiKey: "old-key")

private func json(_ text: String) -> ByteBuffer { ByteBuffer(string: text) }

// MARK: CredentialStore

@Test func credentialStoreRoundTripsWithPrivatePermissionsAndSurvivesCorruption() throws {
    let root = try scratchDirectory(); defer { try? FileManager.default.removeItem(at: root) }
    let directory = root.appendingPathComponent("nested/config").path // created on demand
    let store = CredentialStore(directory: directory)
    #expect(store.load() == nil)
    try store.clear() // missing file is fine
    let first = SavedCredentials(url: "http://nas:8096", apiKey: "k1")
    try store.save(first)
    #expect(store.load() == first)
    let mode = try FileManager.default.attributesOfItem(atPath: store.path)[.posixPermissions] as? Int
    #expect(mode == 0o600)
    try store.update { current in
        var next = try #require(current)
        next.userID = "bbbb2222"; next.playbackToken = "token"; next.viewerName = "kid"
        return next
    }
    #expect(store.load()?.playbackToken == "token" && store.load()?.apiKey == "k1")
    #expect((try FileManager.default.attributesOfItem(atPath: store.path)[.posixPermissions] as? Int) == 0o600)
    // No temp files are left behind.
    #expect(try FileManager.default.contentsOfDirectory(atPath: directory) == ["credentials.json"])
    // Corrupt, empty, wrong-shape and oversized files mean "not connected", not a crash.
    for contents in ["{not json", "", #"{"url":"","apiKey":""}"#, #"{"apiKey":"k"}"#, String(repeating: "x", count: 100_000)] {
        try contents.write(toFile: store.path, atomically: true, encoding: .utf8)
        #expect(store.load() == nil)
    }
    try store.update { _ in nil }
    #expect(!FileManager.default.fileExists(atPath: store.path))
}

// MARK: Configuration precedence

@Test func environmentOverridesSavedCredentials() throws {
    let root = try scratchDirectory(); defer { try? FileManager.default.removeItem(at: root) }
    let store = CredentialStore(directory: root.path)
    try store.save(SavedCredentials(url: "http://saved:8096", apiKey: "saved-key", userID: "bbbb2222", playbackToken: "saved-token", viewerName: "kid"))
    let base = ["PRIMETIME_CONFIG_DIR": root.path]

    let saved = try ServerConfiguration(environment: base, loadSavedCredentials: true)
    #expect(saved.jellyfinSource == .saved)
    #expect(saved.jellyfin?.baseURL.absoluteString == "http://saved:8096")
    #expect(saved.jellyfin?.apiKey == "saved-key" && saved.jellyfin?.userID == "bbbb2222" && saved.jellyfin?.playbackToken == "saved-token")
    #expect(saved.jellyfin?.personalUserID == "bbbb2222")
    #expect(saved.jellyfin?.playbackBaseURL.absoluteString == "http://saved:8096")

    // JELLYFIN_PLAYBACK_URL stays environment-only and applies on top of saved credentials.
    let withPlayback = try ServerConfiguration(environment: base.merging(["JELLYFIN_PLAYBACK_URL": "http://tv.lan:8096"]) { $1 }, loadSavedCredentials: true)
    #expect(withPlayback.jellyfinSource == .saved)
    #expect(withPlayback.jellyfin?.playbackBaseURL.absoluteString == "http://tv.lan:8096")

    let environment = try ServerConfiguration(environment: base.merging(["JELLYFIN_URL": "http://env:8096", "JELLYFIN_API_KEY": "env-key"]) { $1 }, loadSavedCredentials: true)
    #expect(environment.jellyfinSource == .environment)
    #expect(environment.jellyfin?.baseURL.absoluteString == "http://env:8096")
    #expect(environment.jellyfin?.apiKey == "env-key" && environment.jellyfin?.userID == nil && environment.jellyfin?.playbackToken == nil)
    let envViewer = ["JELLYFIN_URL": "http://env:8096", "JELLYFIN_API_KEY": "env-key",
                     "JELLYFIN_USER_ID": "bbbb2222", "JELLYFIN_PLAYBACK_TOKEN": "viewer-token"]
    for (setting, account) in [([String: String](), "bbbb2222"), (["JELLYFIN_PERSONAL_USER_ID": "aaaa1111"], "aaaa1111"),
                               (["JELLYFIN_PERSONAL_USER_ID": ""], nil)] {
        let config = try ServerConfiguration(environment: envViewer.merging(setting) { $1 })
        #expect(config.jellyfin?.userID == "bbbb2222" && config.jellyfin?.playbackToken == "viewer-token")
        #expect(config.jellyfin?.personalUserID == account)
    }
    // The environment's own validation, including its error for partial configuration, is unchanged.
    #expect(throws: ConfigurationError.self) {
        try ServerConfiguration(environment: base.merging(["JELLYFIN_URL": "http://env:8096"]) { $1 }, loadSavedCredentials: true)
    }

    // Saved credentials are only read when asked for, and a bad file or bad values are "not connected".
    #expect(try ServerConfiguration(environment: base).jellyfinSource == .none)
    try "{broken".write(toFile: store.path, atomically: true, encoding: .utf8)
    let corrupt = try ServerConfiguration(environment: base, loadSavedCredentials: true)
    #expect(corrupt.jellyfin == nil && corrupt.jellyfinSource == .none)
    try store.save(SavedCredentials(url: "ftp://nas", apiKey: "k"))
    #expect(try ServerConfiguration(environment: base, loadSavedCredentials: true).jellyfinSource == .none)
    try store.save(SavedCredentials(url: "http://nas", apiKey: "same", userID: "u", playbackToken: "same"))
    #expect(try ServerConfiguration(environment: base, loadSavedCredentials: true).jellyfinSource == .none)
}

// MARK: Connect with an administrator sign-in

@Test func adminSignInCreatesAnAPIKeyAndNeverKeepsThePassword() async throws {
    let fixture = try SetupFixture(); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":" http://nas:8096/ ","username":"admin","password":"adminpw"}"#)) { response in
            #expect(response.status == .ok)
            let body = String(buffer: response.body)
            let ack = try JSONDecoder().decode(SetupAck.self, from: Data(body.utf8))
            #expect(ack.ok && ack.restarting)
        }
    }
    let key = try #require(fixture.jellyfin.createdKey)
    let saved = try #require(fixture.store.load())
    #expect(saved.apiKey == key && saved.apiKey != "old-key")
    #expect(saved.url == "http://nas:8096/")
    #expect(saved.userID == nil && saved.playbackToken == nil)
    #expect(!(try String(contentsOfFile: fixture.store.path, encoding: .utf8)).contains("adminpw"))
    // The key is the new one, the password went only to Jellyfin, and the admin session was logged out.
    #expect(fixture.jellyfin.paths("POST") == ["/Users/AuthenticateByName", "/Auth/Keys?app=PrimeTime", "/Sessions/Logout"])
    let login = try #require(fixture.jellyfin.recorded.first)
    #expect(login.authorization == #"MediaBrowser Client="PrimeTime", Device="PrimeTime Server", DeviceId="primetime-server", Version="0.5""#)
    #expect(login.body.contains("adminpw") && login.body.contains(#""Username":"admin""#))
    #expect(fixture.jellyfin.recorded.dropFirst().allSatisfy { !$0.body.contains("adminpw") })
    #expect(await fixture.reloads.waitForReload())
}

@Test func connectRejectsNonAdminsBadPasswordsAndBadAddresses() async throws {
    let fixture = try SetupFixture(); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://nas:8096","username":"kid","password":"kidpw"}"#)) { response in
            #expect(response.status == .forbidden)
            #expect(String(buffer: response.body).contains("isn't a Jellyfin administrator"))
        }
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://nas:8096","username":"admin","password":"wrong"}"#)) { response in
            #expect(response.status == .unauthorized)
            let body = String(buffer: response.body)
            #expect(body.contains("Jellyfin rejected that username or password.") && !body.contains("wrong") && !body.contains("nas"))
        }
        for address in ["file:///tmp/x", "http://user:pw@nas", "http://nas?api_key=x", "not a url", ""] {
            try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                     body: json(#"{"url":"\#(address)","username":"admin","password":"adminpw"}"#)) { response in
                #expect(response.status == .badRequest)
            }
        }
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://nas:8096"}"#)) { response in
            #expect(response.status == .badRequest)
        }
    }
    // The non-admin session is closed again, nothing was created or saved, and nothing reloaded.
    #expect(fixture.jellyfin.createdKey == nil)
    #expect(fixture.jellyfin.paths("POST").filter { $0 == "/Sessions/Logout" }.count == 1)
    #expect(fixture.store.load() == nil)
    #expect(fixture.reloads.count == 0)
}

@Test func connectWithAnAPIKeyValidatesItFirst() async throws {
    let fixture = try SetupFixture(); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://nas:8096","apiKey":"bogus-key"}"#)) { response in
            #expect(response.status == .unauthorized)
            let body = String(buffer: response.body)
            #expect(body.contains("Jellyfin rejected that API key.") && !body.contains("bogus-key"))
        }
        #expect(fixture.store.load() == nil)
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://nas:8096","apiKey":"old-key"}"#)) { response in
            #expect(response.status == .ok)
        }
    }
    #expect(fixture.store.load() == SavedCredentials(url: "http://nas:8096", apiKey: "old-key"))
    let probe = try #require(fixture.jellyfin.recorded.last)
    #expect(probe.path == "/System/Info" && probe.authorization == #"MediaBrowser Token="old-key""#)
    #expect(await fixture.reloads.waitForReload())
}

@Test func unreachableJellyfinGivesAGenericMessage() async throws {
    var fixture = try SetupFixture(); defer { fixture.cleanup() }
    fixture.services.setupTransport = { _ in throw ConfigurationError("secret-host.internal 10.0.0.9 refused") }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://secret-host.internal:8096","username":"admin","password":"adminpw"}"#)) { response in
            #expect(response.status == .badRequest)
            let body = String(buffer: response.body)
            #expect(body.contains("Couldn't reach Jellyfin at that address."))
            #expect(!body.contains("secret-host") && !body.contains("10.0.0.9"))
        }
    }
}

@Test func connectingAgainClearsTheSavedViewer() async throws {
    let fixture = try SetupFixture(saved: SavedCredentials(url: "http://nas:8096", apiKey: "old-key", userID: "bbbb2222", playbackToken: "tok", viewerName: "kid"))
    defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .post, headers: setupHeaders,
                                 body: json(#"{"url":"http://other:8096","apiKey":"old-key"}"#)) { #expect($0.status == .ok) }
    }
    let saved = try #require(fixture.store.load())
    #expect(saved.url == "http://other:8096" && saved.userID == nil && saved.playbackToken == nil && saved.viewerName == nil)
}

// MARK: Viewer

@Test func viewerMustBeANonAdminWhoseSignInMatches() async throws {
    let fixture = try SetupFixture(saved: connected); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin/users", method: .get) { response in
            #expect(response.status == .ok)
            let users = try JSONDecoder().decode(SetupUsersResponse.self, from: Data(response.body.readableBytesView)).users
            #expect(users.map(\.name) == ["admin", "kid"]) // the disabled account is not offered
            #expect(users.first?.isAdministrator == true && users.last?.isAdministrator == false)
            #expect(!String(buffer: response.body).contains("old-key"))
        }
        // An administrator can't be the viewer, and no sign-in is attempted for one.
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"aaaa1111","password":"adminpw"}"#)) { response in
            #expect(response.status == .badRequest)
            #expect(String(buffer: response.body).contains("regular, non-admin"))
        }
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"nobody","password":"x"}"#)) { #expect($0.status == .badRequest) }
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"bbbb2222","password":"wrong"}"#)) { response in
            #expect(response.status == .unauthorized)
            #expect(String(buffer: response.body).contains("Jellyfin rejected that password."))
        }
        // Jellyfin answering with someone else's id is refused.
        fixture.jellyfin.idReportedForKid = "aaaa1111"
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"bbbb2222","password":"kidpw"}"#)) { #expect($0.status == .badRequest) }
        // So is an account that turned out to be an administrator.
        fixture.jellyfin.idReportedForKid = nil
        fixture.jellyfin.kidIsAdministrator = true
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"bbbb2222","password":"kidpw"}"#)) { #expect($0.status == .badRequest) }
    }
    #expect(fixture.store.load() == connected)
    #expect(fixture.jellyfin.recorded.filter { $0.path == "/Users/AuthenticateByName" && $0.body.contains("adminpw") }.isEmpty)
    #expect(fixture.reloads.count == 0)
}

@Test func viewerSignInSavesTheTokenWithoutThePassword() async throws {
    let fixture = try SetupFixture(saved: connected); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"BBBB2222","password":"kidpw"}"#)) { response in
            #expect(response.status == .ok)
            let body = String(buffer: response.body)
            let ack = try JSONDecoder().decode(SetupAck.self, from: Data(body.utf8))
            #expect(ack.ok && ack.restarting)
        }
    }
    let saved = try #require(fixture.store.load())
    #expect(saved.apiKey == "old-key" && saved.url == "http://nas:8096")
    #expect(saved.userID == "bbbb2222" && saved.viewerName == "kid")
    #expect(saved.playbackToken?.hasPrefix("session-") == true && saved.playbackToken != saved.apiKey)
    #expect(!(try String(contentsOfFile: fixture.store.path, encoding: .utf8)).contains("kidpw"))
    // The result is a configuration the server accepts.
    let configuration = try ServerConfiguration(environment: ["PRIMETIME_CONFIG_DIR": fixture.root.path], loadSavedCredentials: true)
    #expect(configuration.jellyfinSource == .saved && configuration.jellyfin?.playbackToken == saved.playbackToken)
    // A first viewer isn't pinned as "no personal account"; it supplies favorites and watch history.
    #expect(saved.personalAccount == nil && configuration.jellyfin?.personalUserID == "bbbb2222")
    #expect(await fixture.reloads.waitForReload())
}

@Test func viewerNeedsAConnectionFirst() async throws {
    let fixture = try SetupFixture(); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin/users", method: .get) { #expect($0.status == .serviceUnavailable) }
        try await client.execute(uri: "/api/setup/jellyfin/viewer", method: .post, headers: setupHeaders,
                                 body: json(#"{"userId":"bbbb2222","password":"kidpw"}"#)) { #expect($0.status == .serviceUnavailable) }
    }
}

// MARK: Status, forgetting, guards

@Test func statusNeverLeaksSecrets() async throws {
    let fixture = try SetupFixture(saved: SavedCredentials(url: "http://nas:8096", apiKey: "very-secret-key", userID: "bbbb2222", playbackToken: "very-secret-token", viewerName: "kid"))
    defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .get) { response in
            let body = String(buffer: response.body)
            #expect(response.status == .ok)
            #expect(!body.contains("very-secret"))
            let status = try #require(try JSONSerialization.jsonObject(with: Data(body.utf8)) as? [String: Any])
            #expect(status["source"] as? String == "saved" && status["url"] as? String == "http://nas:8096")
            #expect(status["apiKeySaved"] as? Bool == true && status["viewerUserId"] as? String == "bbbb2222" && status["viewerName"] as? String == "kid")
            #expect(status["personalUserId"] as? String == "bbbb2222" && status["personalName"] as? String == "kid")
            #expect(status["personalDataState"] as? String == "ready")
        }
    }
    let empty = try SetupFixture(); defer { empty.cleanup() }
    try await empty.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .get) { response in
            let status = try #require(try JSONSerialization.jsonObject(with: Data(response.body.readableBytesView)) as? [String: Any])
            #expect(status["source"] as? String == "none" && status["apiKeySaved"] as? Bool == false)
            #expect(status["url"] is NSNull && status["viewerUserId"] is NSNull && status["viewerName"] is NSNull)
            #expect(status["personalUserId"] is NSNull && status["personalName"] is NSNull)
            #expect(status["personalDataState"] as? String == "none")
        }
    }
}

@Test func forgettingCredentialsRemovesTheFileAndReloads() async throws {
    let fixture = try SetupFixture(saved: connected); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .delete, headers: setupHeaders) { response in
            #expect(response.status == .ok)
            #expect(String(buffer: response.body).contains(#""restarting":true"#))
        }
    }
    #expect(!FileManager.default.fileExists(atPath: fixture.store.path))
    #expect(await fixture.reloads.waitForReload())
    // With nothing connected it is a no-op that doesn't reload.
    let none = try SetupFixture(); defer { none.cleanup() }
    try await none.run { client in
        try await client.execute(uri: "/api/setup/jellyfin", method: .delete, headers: setupHeaders) { response in
            #expect(response.status == .ok)
            #expect(String(buffer: response.body).contains(#""restarting":false"#))
        }
    }
    try await Task.sleep(for: .milliseconds(50))
    #expect(none.reloads.count == 0)
}

@Test func changesNeedTheSetupHeader() async throws {
    let fixture = try SetupFixture(saved: connected); defer { fixture.cleanup() }
    try await fixture.run { client in
        for (uri, method, body) in [("/api/setup/jellyfin", HTTPRequest.Method.post, #"{"url":"http://nas:8096","username":"admin","password":"adminpw"}"#),
                                    ("/api/setup/jellyfin/viewer", .post, #"{"userId":"bbbb2222","password":"kidpw"}"#),
                                    ("/api/setup/jellyfin/personal-account", .put, #"{"userId":"aaaa1111"}"#),
                                    ("/api/setup/jellyfin", .delete, "")] {
            try await client.execute(uri: uri, method: method, body: json(body)) { #expect($0.status == .forbidden) }
            // A wrong value is no better than none; a text/plain form post carries neither.
            try await client.execute(uri: uri, method: method, headers: [HTTPField.Name("X-PrimeTime-Setup")!: "0", .contentType: "text/plain"], body: json(body)) {
                #expect($0.status == .forbidden)
            }
        }
    }
    #expect(fixture.store.load() == connected)
    #expect(fixture.jellyfin.recorded.isEmpty)
    #expect(fixture.reloads.count == 0)
}

@Test func environmentConfigurationCannotBeChangedFromTheWebUI() async throws {
    let fixture = try SetupFixture(saved: connected, source: .environment); defer { fixture.cleanup() }
    try await fixture.run { client in
        for (uri, method, body) in [("/api/setup/jellyfin", HTTPRequest.Method.post, #"{"url":"http://nas:8096","apiKey":"x"}"#),
                                    ("/api/setup/jellyfin/viewer", .post, #"{"userId":"bbbb2222","password":"kidpw"}"#),
                                    ("/api/setup/jellyfin/personal-account", .put, #"{"userId":null}"#),
                                    ("/api/setup/jellyfin", .delete, "")] {
            try await client.execute(uri: uri, method: method, headers: setupHeaders, body: json(body)) { response in
                #expect(response.status == .conflict)
                #expect(String(buffer: response.body).contains("Jellyfin is configured with environment variables on the container. Change them there."))
            }
        }
        try await client.execute(uri: "/api/setup/jellyfin", method: .get) { response in
            #expect(response.status == .ok)
            let status = try #require(try JSONSerialization.jsonObject(with: Data(response.body.readableBytesView)) as? [String: Any])
            #expect(status["source"] as? String == "environment" && status["apiKeySaved"] as? Bool == false)
            #expect(!String(buffer: response.body).contains("old-key"))
        }
    }
    #expect(fixture.store.load() == connected) // the file is untouched
    #expect(fixture.reloads.count == 0)
}

@Test func unconfiguredErrorsPointToChannelsAndLibrary() async throws {
    let services = AppServices(provider: nil, db: try testDatabase())
    try await Application(router: makeRouter(services: services)).test(.router) { client in
        try await client.execute(uri: "/jellyfin/ping", method: .get) { response in
            #expect(response.status == .serviceUnavailable)
            #expect(String(buffer: response.body).contains("Jellyfin is not connected. Open Channels or Library to connect Jellyfin (or set JELLYFIN_URL and JELLYFIN_API_KEY on the container)."))
        }
    }
}

@Test func savedWebConnectionCanReadAndSyncTheLibraryBeforeChoosingAPlaybackUser() async throws {
    let fixture = try SetupFixture(saved: connected); defer { fixture.cleanup() }
    try await fixture.run { client in
        try await client.execute(uri: "/api/library/test", method: .get) { response in
            #expect(response.status == .ok)
            let result = try JSONDecoder().decode(ConnectionTest.self, from: Data(buffer: response.body))
            #expect(result.ok && result.libraries.map(\.name) == ["Movies"])
        }
    }
    await fixture.services.sync.runFull(trigger: "test")
    #expect(await fixture.services.sync.status.lastSuccessAt != nil)
    #expect(try fixture.services.db.query("SELECT title FROM items WHERE provider_id = 'movie'").first?.string("title") == "Example")
    let requests = fixture.jellyfin.paths("GET")
    let itemRequests = requests.filter { $0.hasPrefix("/Items?") }
    #expect(!requests.contains("/Users"))
    #expect(!itemRequests.isEmpty)
    #expect(itemRequests.allSatisfy { $0.contains("enableUserData=false") && !$0.contains("userId=") })
    let provider = try #require(fixture.services.provider)
    #expect(provider.streamURL(itemID: "movie") == nil)
    await #expect(throws: JellyfinError.self) { try await provider.markPlayed(itemID: "movie") }
    #expect(fixture.jellyfin.paths("POST").isEmpty)
}

@Test func connectionTestAcceptsEnvironmentConnectionWithoutAnAccountAndRejectsInvalidKeys() async throws {
    let invalid = try SetupFixture(saved: SavedCredentials(url: connected.url, apiKey: "invalid"))
    let environment = try SetupFixture(saved: connected, source: .environment)
    defer { invalid.cleanup(); environment.cleanup() }
    for (fixture, failure) in [(invalid, ConnectionTest.Failure.credentials), (environment, nil)] {
        try await fixture.run { client in
            try await client.execute(uri: "/api/library/test", method: .get) { response in
                #expect(response.status == .ok)
                let result = try JSONDecoder().decode(ConnectionTest.self, from: Data(buffer: response.body))
                #expect(result.ok == (failure == nil) && result.failure == failure)
            }
        }
    }
    await environment.services.sync.runFull(trigger: "test")
    #expect(await environment.services.sync.status.lastSuccessAt != nil)
    #expect(!environment.jellyfin.paths("GET").contains("/Users"))
    let item = try #require(environment.services.db.query("SELECT favorite, played FROM items WHERE provider_id = 'movie'").first)
    #expect(item.bool("favorite") == false && item.bool("played") == false)
}

@Test func personalAccountSelectionAcceptsAnAdminAndClearsWithoutChangingThePlaybackLogin() async throws {
    let original = SavedCredentials(url: connected.url, apiKey: connected.apiKey, userID: "bbbb2222",
                                    playbackToken: "viewer-token", viewerName: "kid")
    let fixture = try SetupFixture(saved: original)
    defer { fixture.cleanup() }
    try await fixture.run { client in
        for unavailable in ["cccc3333", "dddd4444"] {
            try await client.execute(uri: "/api/setup/jellyfin/personal-account", method: .put, headers: setupHeaders,
                                     body: json(#"{"userId":"\#(unavailable)"}"#)) { #expect($0.status == .badRequest) }
        }
        try await client.execute(uri: "/api/setup/jellyfin/personal-account", method: .put, headers: setupHeaders,
                                 body: json(#"{"userId":"aaaa1111"}"#)) { #expect($0.status == .ok) }
        let saved = try #require(fixture.store.load())
        #expect(saved.personalAccount == .init(userID: "aaaa1111", name: "admin"))
        #expect(saved.userID == original.userID && saved.playbackToken == original.playbackToken && saved.apiKey == original.apiKey)
        let configuration = try ServerConfiguration(environment: ["PRIMETIME_CONFIG_DIR": fixture.root.path], loadSavedCredentials: true)
        #expect(configuration.jellyfin?.personalUserID == "aaaa1111")
        #expect(configuration.jellyfin?.userID == "bbbb2222")

        try await client.execute(uri: "/api/setup/jellyfin/personal-account", method: .put, headers: setupHeaders,
                                 body: json(#"{"userId":null}"#)) { #expect($0.status == .ok) }
        let cleared = try ServerConfiguration(environment: ["PRIMETIME_CONFIG_DIR": fixture.root.path], loadSavedCredentials: true)
        #expect(cleared.jellyfin?.personalUserID == nil && cleared.jellyfin?.userID == "bbbb2222")
    }
    #expect(fixture.jellyfin.paths("POST").isEmpty)
}

@Test func switchingPersonalAccountsClearsPreviousValuesAndReenablesMatchesAfterFullSync() async throws {
    let fixture = try SetupFixture(saved: SavedCredentials(url: connected.url, apiKey: connected.apiKey, userID: "bbbb2222"))
    defer { fixture.cleanup() }
    let db = fixture.services.db
    let cache = PersonalDataCache(db: db)
    let viewer = try #require(fixture.services.provider as? JellyfinClient)
    try cache.prepare(for: viewer.configuration)
    await fixture.services.sync.runFull(trigger: "test")
    try db.run("UPDATE items SET favorited_at = '2000-01-01T00:00:00Z' WHERE favorite = 1")
    let initial = try #require(db.query("SELECT favorite, played FROM items").first)
    #expect(initial.bool("favorite") == true && initial.bool("played") == true)

    let admin = try JellyfinConfiguration(url: connected.url, apiKey: connected.apiKey, userID: "bbbb2222",
                                        personalAccount: .init(userID: "aaaa1111"))
    try cache.prepare(for: admin)
    #expect(try cache.state() == .pending)
    #expect(try db.query("SELECT id FROM items WHERE favorite = 1 OR played = 1 OR favorited_at IS NOT NULL").isEmpty)
    let pending = try RuleIndex.load(db)
    let favorite = try RuleExpression.parse("FAVORITE")
    let negative = try RuleExpression.parse("NOT (FAVORITE OR WATCHED)", allowRetired: true)
    let row = RuleNode.term(RuleRow(field: "favorite", op: "isNot", value: .bool(true)))
    #expect(pending.evaluate(favorite, types: [.movie]).isEmpty)
    #expect(pending.evaluate(negative, types: [.movie]).isEmpty)
    #expect(pending.evaluate(row, types: [.movie]).isEmpty)
    #expect(try pending.evaluate(RuleExpression.parse(#"NOT FAVORITE OR TITLE "=Example""#), types: [.movie]).count == 1)

    let provider = JellyfinClient(configuration: admin, source: .saved, transport: fixture.jellyfin.transport)
    let sync = LibrarySync(db: db, provider: provider)
    await sync.runFull(trigger: "reconnect")
    #expect(try cache.state() == .ready)
    #expect(try !cache.containsViewerData(for: provider))
    let selected = try #require(db.query("SELECT favorite, played, favorited_at FROM items").first)
    #expect(selected.bool("favorite") == true && selected.bool("played") == false)
    #expect(selected.string("favorited_at") != "2000-01-01T00:00:00Z")
    #expect(try RuleIndex.load(db).evaluate(favorite, types: [.movie]).count == 1)

    let noAccount = try JellyfinConfiguration(url: connected.url, apiKey: connected.apiKey,
                                             userID: "bbbb2222", personalAccount: .init())
    try cache.prepare(for: noAccount)
    #expect(try cache.state() == .none)
    #expect(try RuleIndex.load(db).evaluate(negative, types: [.movie]).isEmpty)
}
// MARK: Backups

@Test func backupsNeverContainCredentials() throws {
    let root = try scratchDirectory(); defer { try? FileManager.default.removeItem(at: root) }
    let store = CredentialStore(directory: root.path)
    try store.save(SavedCredentials(url: "http://nas:8096", apiKey: "backup-secret-key", userID: "u", playbackToken: "backup-secret-token"))
    let db = try Database(path: ":memory:"); try db.migrate()
    let backup = try Backups.export(db: db, directory: root.path)
    let archive = try JSONDecoder().decode(BackupArchive.self, from: backup)
    #expect(archive.files.map(\.path) == ["primetime.sqlite"])
    #expect(!archive.files.contains { $0.path.contains("credentials") })
    let text = String(decoding: backup, as: UTF8.self)
    #expect(!text.contains("backup-secret") && !text.contains("credentials"))
    #expect(!Backups.validPath("credentials.json"))
    #expect(!Backups.stateNames.contains("credentials.json"))
}

// MARK: Reload signal

@Test func reloadSignalWakesTheWaiterOnceFiredEvenBeforeItWaits() async {
    let early = ReloadSignal()
    early.fire()
    await early.wait() // returns immediately: the signal was buffered

    let late = ReloadSignal()
    async let woken: Void = late.wait()
    try? await Task.sleep(for: .milliseconds(20))
    late.fire()
    await woken

    let cancelled = Task { await ReloadSignal().wait() }
    cancelled.cancel()
    await cancelled.value // a waiter that is cancelled gives up
}

// MARK: Sync failure diagnostics

@Test func sync400NamesTheEndpointAndRejectedParameterButNotItsValue() async throws {
    let body = #"{"title":"One or more validation errors occurred.","errors":{"userId":["The value 'secret-name' is not valid."]}}"#
    let client = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://nas:8096", apiKey: "admin-key", userID: "bob")) { _ in
        HTTPResult(status: 400, data: Data(body.utf8))
    }
    do {
        _ = try await client.items(ids: ["x"])
        Issue.record("expected a failure")
    } catch let error as JellyfinError {
        let text = error.description
        #expect(text.contains("HTTP 400 for Items"))
        #expect(text.contains("userId"))
        #expect(text.contains("not their username"))
        #expect(!text.contains("secret-name") && !text.contains("admin-key"))
    }
}

@Test func nonValidationFailuresStayGeneric() async throws {
    let client = JellyfinClient(configuration: try JellyfinConfiguration(url: "http://nas:8096", apiKey: "k", userID: "bob")) { _ in
        HTTPResult(status: 500, data: Data(#"{"errors":{"userId":["x"]}}"#.utf8))
    }
    do { _ = try await client.libraries(); Issue.record("expected a failure") }
    catch let error as JellyfinError { #expect(error.description == "Jellyfin returned HTTP 500 for Library/VirtualFolders.") }
}
