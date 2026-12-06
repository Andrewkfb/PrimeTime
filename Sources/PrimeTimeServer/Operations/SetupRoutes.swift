import Foundation
import HTTPTypes
import Hummingbird

/// Asks the server to rebuild itself from the current configuration. One signal per server generation.
final class ReloadSignal: Sendable {
    private let stream: AsyncStream<Void>
    private let continuation: AsyncStream<Void>.Continuation

    init() {
        (stream, continuation) = AsyncStream.makeStream(of: Void.self, bufferingPolicy: .bufferingNewest(1))
    }

    func fire() { continuation.yield() }

    /// Returns once `fire()` has been called (or the waiting task is cancelled).
    func wait() async {
        for await _ in stream { return }
    }
}

struct JellyfinSetupStatus: ResponseCodable {
    var source: String
    var url: String?
    var apiKeySaved: Bool
    var viewerUserId: String?
    var viewerName: String?
    var personalUserId: String? = nil
    var personalName: String? = nil
    var personalDataState = PersonalDataCache.State.none.rawValue
    var legacyPlaybackAvailable = true

    // Nulls are part of the contract, so they are written out rather than omitted.
    enum CodingKeys: String, CodingKey {
        case source, url, apiKeySaved, viewerUserId, viewerName, personalUserId, personalName, personalDataState, legacyPlaybackAvailable
    }
    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(source, forKey: .source)
        try container.encode(url, forKey: .url)
        try container.encode(apiKeySaved, forKey: .apiKeySaved)
        try container.encode(viewerUserId, forKey: .viewerUserId)
        try container.encode(viewerName, forKey: .viewerName)
        try container.encode(personalUserId, forKey: .personalUserId)
        try container.encode(personalName, forKey: .personalName)
        try container.encode(personalDataState, forKey: .personalDataState)
        try container.encode(legacyPlaybackAvailable, forKey: .legacyPlaybackAvailable)
    }
}

struct SetupUsersResponse: ResponseCodable {
    struct User: Codable { var id: String; var name: String; var isAdministrator: Bool }
    var users: [User]
}

struct SetupAck: ResponseCodable {
    var ok = true
    var restarting: Bool
}

private struct ConnectRequest: Decodable {
    var url: String
    var username: String?
    var password: String?
    var apiKey: String?
}

private struct ViewerRequest: Decodable {
    var userId: String
    var password: String
}

private struct PersonalAccountRequest: Decodable {
    var userId: String?
}

private let setupHeader = HTTPField.Name("X-PrimeTime-Setup")!

/// Mutating setup calls need a custom header, which a cross-site HTML form cannot send, and are refused
/// while environment variables own the connection.
private func requireSetupChange(_ request: Request, services: AppServices) throws {
    guard request.headers[setupHeader] == "1" else {
        throw HTTPError(.forbidden, message: "This request must come from the PrimeTime admin page.")
    }
    guard services.jellyfinSource != .environment else {
        throw HTTPError(.conflict, message: "Jellyfin is configured with environment variables on the container. Change them there.")
    }
}

private func requireCredentialStore(_ services: AppServices) throws -> CredentialStore {
    guard let store = services.credentials else {
        throw HTTPError(.serviceUnavailable, message: "PrimeTime can't save Jellyfin settings here.")
    }
    return store
}

/// Saves the change, answers, and only then rebuilds the server, so the browser gets its response.
private func acknowledgeAndReload(_ services: AppServices) -> SetupAck {
    let reload = services.reload, delay = services.reloadDelay
    Task {
        try? await Task.sleep(for: delay)
        reload()
    }
    return SetupAck(restarting: true)
}

private func configuredClient(_ services: AppServices) throws -> (JellyfinSetupClient, JellyfinConfiguration) {
    guard let configuration = (try requireProvider(services.provider) as? JellyfinClient)?.configuration else {
        throw HTTPError(.serviceUnavailable, message: "Jellyfin is not connected.")
    }
    return (JellyfinSetupClient(baseURL: configuration.baseURL, transport: services.setupTransport), configuration)
}

func addSetupRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    api.get("setup/jellyfin") { _, _ -> JellyfinSetupStatus in
        guard services.jellyfinSource != .none, let configuration = (services.provider as? JellyfinClient)?.configuration else {
            return JellyfinSetupStatus(source: JellyfinSource.none.rawValue, url: nil, apiKeySaved: false, viewerUserId: nil, viewerName: nil,
                                       legacyPlaybackAvailable: !services.usesPrivateTuner)
        }
        let client = JellyfinSetupClient(baseURL: configuration.baseURL, transport: services.setupTransport)
        var name = services.jellyfinSource == .saved ? services.credentials?.load()?.viewerName : nil
        if name == nil, let id = configuration.userID {
            name = await client.userName(id: id, apiKey: configuration.apiKey)
        }
        let accountID = configuration.personalUserID
        var accountName = configuration.personalAccount?.name
        if let accountID, accountName == nil {
            if let viewer = configuration.userID, sameJellyfinID(viewer, accountID) {
                accountName = name
            } else {
                accountName = await client.userName(id: accountID, apiKey: configuration.apiKey)
            }
        }
        let state = accountID == nil ? .none : try PersonalDataCache(db: services.db).state()
        return JellyfinSetupStatus(source: services.jellyfinSource.rawValue, url: configuration.baseURL.absoluteString,
                                   apiKeySaved: services.jellyfinSource == .saved,
                                   viewerUserId: configuration.userID, viewerName: configuration.userID == nil ? nil : name,
                                   personalUserId: accountID, personalName: accountName, personalDataState: state.rawValue,
                                   legacyPlaybackAvailable: !services.usesPrivateTuner)
    }

    api.get("setup/jellyfin/users") { _, _ -> SetupUsersResponse in
        let (client, configuration) = try configuredClient(services)
        let users = try await client.users(apiKey: configuration.apiKey)
            .filter { !$0.isDisabled && !$0.name.isEmpty }
            .sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        return SetupUsersResponse(users: users.map { .init(id: $0.id, name: $0.name, isAdministrator: $0.isAdministrator) })
    }

    api.post("setup/jellyfin") { request, context -> SetupAck in
        try requireSetupChange(request, services: services)
        let store = try requireCredentialStore(services)
        let body = try await request.decode(as: ConnectRequest.self, context: context)
        let address = body.url.trimmingCharacters(in: .whitespacesAndNewlines)
        let typedKey = body.apiKey?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let username = body.username?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard let base = (try? JellyfinConfiguration(url: address, apiKey: "-"))?.baseURL else {
            throw HTTPError(.badRequest, message: "Enter Jellyfin's address as http:// or https:// followed by the host and port, without a password or query.")
        }
        let client = JellyfinSetupClient(baseURL: base, transport: services.setupTransport)
        let apiKey: String
        if !typedKey.isEmpty {
            guard (try? JellyfinConfiguration(url: address, apiKey: typedKey)) != nil else {
                throw HTTPError(.badRequest, message: "That API key isn't valid.")
            }
            try await client.validate(apiKey: typedKey)
            apiKey = typedKey
        } else if !username.isEmpty {
            // The password is used for this one sign-in and is not kept anywhere.
            let admin = try await client.authenticate(username: username, password: body.password ?? "",
                                                      rejected: "Jellyfin rejected that username or password.")
            guard admin.isAdministrator else {
                await client.logout(token: admin.token)
                throw HTTPError(.forbidden, message: "That account isn't a Jellyfin administrator.")
            }
            do {
                apiKey = try await client.createAPIKey(adminToken: admin.token)
            } catch {
                await client.logout(token: admin.token)
                throw error
            }
            await client.logout(token: admin.token)
            guard (try? JellyfinConfiguration(url: address, apiKey: apiKey)) != nil else {
                throw HTTPError(.badRequest, message: JellyfinSetupClient.unexpected)
            }
        } else {
            throw HTTPError(.badRequest, message: "Enter a Jellyfin administrator username and password, or an API key.")
        }
        // A new connection means the viewer has to be chosen again.
        try store.save(SavedCredentials(url: address, apiKey: apiKey))
        return acknowledgeAndReload(services)
    }

    if !services.usesPrivateTuner {
        api.post("setup/jellyfin/viewer") { request, context -> SetupAck in
            try requireSetupChange(request, services: services)
            let store = try requireCredentialStore(services)
            let (client, configuration) = try configuredClient(services)
            let body = try await request.decode(as: ViewerRequest.self, context: context)
            guard let user = try await client.users(apiKey: configuration.apiKey).first(where: { sameJellyfinID($0.id, body.userId) }),
                  !user.isDisabled else {
                throw HTTPError(.badRequest, message: "That Jellyfin user wasn't found.")
            }
            guard !user.isAdministrator else {
                throw HTTPError(.badRequest, message: "Choose a regular, non-admin Jellyfin user. PrimeTime plays video with that user's sign-in, which an administrator's shouldn't be.")
            }
            let account = try await client.authenticate(username: user.name, password: body.password,
                                                        rejected: "Jellyfin rejected that password.")
            guard sameJellyfinID(account.userID, user.id), !account.isAdministrator, account.token != configuration.apiKey,
                  (try? JellyfinConfiguration(url: configuration.baseURL.absoluteString, apiKey: configuration.apiKey,
                                              userID: account.userID, playbackToken: account.token)) != nil else {
                throw HTTPError(.badRequest, message: "Choose a regular, non-admin Jellyfin user. PrimeTime plays video with that user's sign-in, which an administrator's shouldn't be.")
            }
            try store.update { current in
                guard var saved = current, saved.apiKey == configuration.apiKey else {
                    throw HTTPError(.conflict, message: "Jellyfin settings changed while you were working. Reload the page and try again.")
                }
                // Changing viewers keeps the inherited personal account. A first viewer has none to
                // keep, so it stays inherited and the new viewer supplies favorites and watch history.
                if saved.personalAccount == nil, saved.userID != nil {
                    saved.personalAccount = .init(userID: saved.userID, name: saved.viewerName)
                }
                saved.userID = account.userID
                saved.playbackToken = account.token
                saved.viewerName = user.name
                return saved
            }
            return acknowledgeAndReload(services)
        }
    }

    api.put("setup/jellyfin/personal-account") { request, context -> SetupAck in
        try requireSetupChange(request, services: services)
        let store = try requireCredentialStore(services)
        let (client, configuration) = try configuredClient(services)
        let body = try await request.decode(as: PersonalAccountRequest.self, context: context)
        var account = SavedCredentials.PersonalAccount()
        if let id = body.userId {
            guard let user = try await client.users(apiKey: configuration.apiKey).first(where: {
                sameJellyfinID($0.id, id) && !$0.isDisabled && !$0.name.isEmpty
            }), (try? JellyfinConfiguration(url: configuration.baseURL.absoluteString, apiKey: configuration.apiKey,
                                            personalAccount: .init(userID: user.id))) != nil else {
                throw HTTPError(.badRequest, message: "That Jellyfin account is unavailable.")
            }
            account = .init(userID: user.id, name: user.name)
        }
        try store.update { current in
            guard var saved = current, saved.apiKey == configuration.apiKey,
                  URL(string: saved.url) == configuration.baseURL else {
                throw HTTPError(.conflict, message: "Jellyfin settings changed while you were working. Reload the page and try again.")
            }
            saved.personalAccount = account
            return saved
        }
        return acknowledgeAndReload(services)
    }

    api.delete("setup/jellyfin") { request, _ -> SetupAck in
        try requireSetupChange(request, services: services)
        let store = try requireCredentialStore(services)
        try store.clear()
        guard services.jellyfinSource == .saved else { return SetupAck(restarting: false) }
        return acknowledgeAndReload(services)
    }
}
