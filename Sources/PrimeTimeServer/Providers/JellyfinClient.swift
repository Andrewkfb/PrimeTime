import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import PrimeTimeCore

enum JellyfinError: Error, CustomStringConvertible {
    case invalidResponse
    case httpStatus(Int)
    /// A refused request, naming the endpoint and (for HTTP 400) which parameters Jellyfin rejected.
    /// Parameter names only: Jellyfin echoes the offending values, which can include credentials or paths.
    case rejected(status: Int, endpoint: String, parameters: [String])
    case userRequired(count: Int)
    case playbackUserRequired

    var description: String {
        switch self {
        case .invalidResponse: "Jellyfin sent an invalid response."
        case .httpStatus(let status): "Jellyfin returned HTTP \(status)."
        case .rejected(let status, let endpoint, let parameters):
            "Jellyfin returned HTTP \(status) for \(endpoint)"
                + (parameters.isEmpty ? "." : " (rejected: \(parameters.joined(separator: ", ")))."
                    + (parameters.contains { $0.lowercased() == "userid" }
                        ? " Check the Jellyfin user setting: it must be the user's ID, not their username." : ""))
        case .userRequired(let count):
            "Jellyfin has \(count) users. Set JELLYFIN_USER_ID to the user whose watch state PrimeTime reads."
        case .playbackUserRequired:
            "Choose a playback user in PrimeTime's Jellyfin connection settings first."
        }
    }
}

struct HTTPResult: Sendable {
    var status: Int
    var headers: [String: String] = [:]
    var data: Data

    func header(_ name: String) -> String? {
        headers.first { $0.key.caseInsensitiveCompare(name) == .orderedSame }?.value
    }
}

/// The resolved Jellyfin user, looked up once when JELLYFIN_USER_ID isn't set.
private actor UserCache {
    var userID: String?
    func set(_ id: String) { userID = id }
}

struct JellyfinClient: LibraryProvider {
    typealias Transport = @Sendable (URLRequest) async throws -> HTTPResult
    /// Items per request when looking items up by ID (bounds the URL length).
    static let pageSize = 200
    /// Items per page when reading a whole library. Each item carries people, streams and sources, which a
    /// NAS-hosted Jellyfin can take minutes to build for 200 items; a page that times out is retried at half
    /// the size, down to `minimumLibraryPageSize`.
    static let libraryPageSize = 50
    static let minimumLibraryPageSize = 5
    static let fields = "Path,Genres,Tags,People,Overview,ProviderIds,MediaStreams,MediaSources,DateCreated,"
        + "SortName,ParentId,OfficialRating,PremiereDate,Studios"

    let configuration: JellyfinConfiguration
    let transport: Transport
    private let source: JellyfinSource
    /// Paged `/Items` reads. A 200-item page with people and streams can take Jellyfin well over 10 seconds
    /// to build on a NAS, so these get their own longer timeouts; everything else stays short.
    let libraryTransport: Transport
    private let userCache = UserCache()
    private let playbackAccess = PlaybackAccess()

    init(configuration: JellyfinConfiguration, source: JellyfinSource = .environment, transport: Transport? = nil) {
        self.configuration = configuration
        self.transport = transport ?? Self.defaultTransport()
        self.source = source
        self.libraryTransport = transport ?? Self.defaultTransport(requestTimeout: 60, resourceTimeout: 180)
    }

    /// The real network transport: short timeouts by default and no redirects, so credentials can't be forwarded.
    static func defaultTransport(requestTimeout: TimeInterval = 10, resourceTimeout: TimeInterval = 30) -> Transport {
        let settings = URLSessionConfiguration.ephemeral
        settings.timeoutIntervalForRequest = requestTimeout
        settings.timeoutIntervalForResource = resourceTimeout
        let session = URLSession(configuration: settings, delegate: NoRedirects(), delegateQueue: nil)
        return { request in
            let (data, response) = try await session.data(for: request)
            guard let response = response as? HTTPURLResponse else { throw JellyfinError.invalidResponse }
            var headers: [String: String] = [:]
            for (key, value) in response.allHeaderFields {
                if let key = key as? String, let value = value as? String { headers[key] = value }
            }
            return HTTPResult(status: response.statusCode, headers: headers, data: data)
        }
    }

    // MARK: Requests

    private func url(_ path: String, query: [String: String] = [:], baseURL: URL? = nil) -> URL {
        let base = (baseURL ?? configuration.baseURL).appendingPathComponent(path)
        guard !query.isEmpty, var components = URLComponents(url: base, resolvingAgainstBaseURL: false) else {
            return base
        }
        components.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
        // HTTP query parsers commonly interpret a literal plus as a space.
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return components.url ?? base
    }

    private func request(_ url: URL, accept: String = "application/json", range: String? = nil) -> URLRequest {
        var request = URLRequest(url: url)
        // Jellyfin 12 rejects the legacy X-Emby-Token header with 401.
        request.setValue("MediaBrowser Token=\"\(configuration.apiKey)\"", forHTTPHeaderField: "Authorization")
        request.setValue(accept, forHTTPHeaderField: "Accept")
        if let range { request.setValue(range, forHTTPHeaderField: "Range") }
        return request
    }

    private func get<T: Decodable>(_ type: T.Type, _ path: String, query: [String: String] = [:],
                                   libraryRead: Bool = false) async throws -> T {
        let result = try await (libraryRead ? libraryTransport : transport)(request(url(path, query: query)))
        guard result.status == 200 else {
            throw JellyfinError.rejected(status: result.status, endpoint: path,
                                         parameters: result.status == 400 ? Self.rejectedParameters(result.data) : [])
        }
        return try JSONDecoder().decode(T.self, from: result.data)
    }

    /// Parameter names from an ASP.NET validation response (`{"errors":{"userId":[...]}}`); never the values.
    static func rejectedParameters(_ body: Data) -> [String] {
        guard let object = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
              let errors = object["errors"] as? [String: Any] else { return [] }
        return errors.keys.filter { $0.count <= 40 && $0.allSatisfy { $0.isLetter || $0.isNumber || $0 == "_" } }
            .sorted().prefix(5).map { $0 }
    }

    func userID() async throws -> String {
        if let id = configuration.userID { return id }
        guard source != .saved else { throw JellyfinError.playbackUserRequired }
        if let id = await userCache.userID { return id }
        let users = try await get([JellyfinUser].self, "Users")
        guard users.count == 1 else { throw JellyfinError.userRequired(count: users.count) }
        await userCache.set(users[0].id)
        return users[0].id
    }

    /// Fetches every page of an `/Items` query.
    private func allItems(_ query: [String: String], fields: String = Self.fields) async throws -> [JellyfinItem] {
        var query = query
        query["userId"] = configuration.personalUserID
        query["enableUserData"] = configuration.personalUserID == nil ? "false" : "true"
        query["fields"] = fields
        query["enableImageTypes"] = "Primary"
        query["imageTypeLimit"] = "1"
        var limit = Self.libraryPageSize
        var items: [JellyfinItem] = []
        while true {
            query["startIndex"] = String(items.count)
            query["limit"] = String(limit)
            let page: JellyfinItemPage
            do {
                page = try await get(JellyfinItemPage.self, "Items", query: query, libraryRead: true)
            } catch let error as URLError where error.code == .timedOut && limit > Self.minimumLibraryPageSize {
                limit = max(Self.minimumLibraryPageSize, limit / 2)
                continue
            }
            if configuration.personalUserID == nil {
                for var item in page.items {
                    item.userData = nil
                    items.append(item)
                }
            } else {
                items += page.items
            }
            if page.items.isEmpty || items.count >= page.totalRecordCount { return items }
        }
    }

    // MARK: LibraryProvider

    func libraryScan() async -> ProviderLibraryScan? {
        guard let tasks = try? await get([JellyfinScheduledTask].self, "ScheduledTasks"),
              let scan = tasks.first(where: { $0.key == "RefreshLibrary" }) else { return nil }
        switch scan.state {
        case "Running", "Cancelling":
            return ProviderLibraryScan(active: true, lastFinishedAt: scan.lastExecutionResult?.endTimeUTC)
        case "Idle":
            return ProviderLibraryScan(active: false, lastFinishedAt: scan.lastExecutionResult?.endTimeUTC)
        default:
            return nil
        }
    }

    func libraries() async throws -> [ProviderLibrary] {
        try await get([VirtualFolder].self, "Library/VirtualFolders").map {
            ProviderLibrary(id: $0.itemID, name: $0.name, kind: $0.collectionType, locations: $0.locations ?? [])
        }
    }

    func items(in library: ProviderLibrary) async throws -> [ProviderItem] {
        let types: String
        switch library.kind {
        case "movies": types = "Movie"
        case "tvshows": types = "Series,Season,Episode"
        case "homevideos": types = "Video"
        case "musicvideos": types = "MusicVideo"
        case nil, "mixed": types = "Movie,Series,Season,Episode,Video"
        default: return []
        }
        return try await allItems(["parentId": library.id, "recursive": "true", "includeItemTypes": types])
            .compactMap(\.providerItem)
    }

    func items(ids: [String]) async throws -> [ProviderItem] {
        var result: [ProviderItem] = []
        for start in stride(from: 0, to: ids.count, by: Self.pageSize) {
            let batch = ids[start..<min(start + Self.pageSize, ids.count)]
            result += try await allItems(["ids": batch.joined(separator: ",")]).compactMap(\.providerItem)
        }
        return result
    }

    func userData(ids: [String]) async throws -> [ProviderUserDataChange] {
        guard configuration.personalUserID != nil else { return [] }
        var result: [ProviderUserDataChange] = []
        for start in stride(from: 0, to: ids.count, by: Self.pageSize) {
            let batch = ids[start..<min(start + Self.pageSize, ids.count)]
            let items = try await allItems(["ids": batch.joined(separator: ","), "enableUserData": "true"], fields: "")
            result += items.compactMap { item in
                guard let data = item.userData else { return nil }
                return ProviderUserDataChange(id: item.id, userData: ProviderUserData(
                    played: data.played ?? false, favorite: data.isFavorite ?? false,
                    playCount: data.playCount ?? 0, positionTicks: data.playbackPositionTicks ?? 0,
                    lastPlayed: data.lastPlayedDate))
            }
        }
        return result
    }

    func collections() async throws -> [ProviderCollection] {
        let sets = try await allItems(["recursive": "true", "includeItemTypes": "BoxSet"])
        var collections: [ProviderCollection] = []
        for set in sets {
            let members = try await allItems(["parentId": set.id])
            collections.append(ProviderCollection(
                id: set.id, title: set.name ?? "Untitled collection", sortTitle: set.sortName, overview: set.overview,
                imageTag: set.imageTags?["Primary"], itemIDs: members.map(\.id)))
        }
        return collections
    }

    func videoFolders(in library: ProviderLibrary) async throws -> [ProviderVideoFolder] {
        guard library.isVideoLibrary else { return [] }
        return try await allItems(["parentId": library.id, "recursive": "true", "includeItemTypes": "Folder"])
            .compactMap { item in
                item.path.map { ProviderVideoFolder(id: item.id, path: $0, favorite: item.userData?.isFavorite ?? false) }
            }
    }

    func streamURL(itemID: String) -> URL? {
        guard playbackAccess.valid, let token = configuration.playbackToken else { return nil }
        return url("Videos/\(itemID)/stream.mp4", query: ["static": "true", "api_key": token], baseURL: configuration.playbackBaseURL)
    }

    func serverVersion() async throws -> String {
        struct Info: Decodable { var Version: String }
        return try await get(Info.self, "System/Info/Public").Version
    }

    /// Verify the token's own identity, not an admin-key lookup of another user's policy.
    func validatePlaybackCredential() async {
        guard let token = configuration.playbackToken, let expected = configuration.userID else {
            playbackAccess.set(false); return
        }
        do {
            var req = request(url("Users/Me"))
            req.setValue("MediaBrowser Token=\"\(token)\"", forHTTPHeaderField: "Authorization")
            let result = try await transport(req)
            struct User: Decodable {
                struct Policy: Decodable { var IsAdministrator: Bool; var EnableMediaPlayback: Bool }
                var Id: String; var Policy: Policy
            }
            guard result.status == 200 else { throw JellyfinError.httpStatus(result.status) }
            let user = try JSONDecoder().decode(User.self, from: result.data)
            playbackAccess.set(user.Id == expected && !user.Policy.IsAdministrator && user.Policy.EnableMediaPlayback)
        } catch { playbackAccess.set(false) }
    }

    func playbackCredentialState() -> String {
        configuration.playbackToken == nil ? "missing" : playbackAccess.valid ? "verified non-admin" : "unverified or unavailable"
    }

    func readBytes(itemID: String, range: ClosedRange<Int64>) async throws -> RangeRead {
        let target = url("Videos/\(itemID)/stream.mp4", query: ["static": "true"])
        let result = try await transport(request(target, accept: "*/*",
                                                 range: "bytes=\(range.lowerBound)-\(range.upperBound)"))
        guard result.status == 206 || result.status == 416 else { throw JellyfinError.httpStatus(result.status) }
        // Content-Range: bytes 0-15/123456 (206) or bytes */123456 (416).
        let total = result.header("Content-Range")?.split(separator: "/").last.flatMap { Int64($0) }
        return RangeRead(data: result.status == 206 ? result.data : Data(), totalSize: total)
    }

    /// The internal origin and API key are used only by the server-side static media transport.
    func tunerSourceRequest(itemID: String, method: String, range: String?) -> URLRequest {
        let target = url("Videos/\(itemID)/stream", query: ["static": "true"])
        var source = request(target, accept: "*/*", range: range)
        source.httpMethod = method
        source.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        return source
    }

    func image(itemID: String, tag: String?, maxHeight: Int) async throws -> (data: Data, contentType: String)? {
        var query = ["maxHeight": String(maxHeight), "quality": "90"]
        if let tag { query["tag"] = tag }
        let result = try await transport(request(url("Items/\(itemID)/Images/Primary", query: query), accept: "image/*"))
        if result.status == 404 { return nil }
        guard result.status == 200 else { throw JellyfinError.httpStatus(result.status) }
        return (result.data, result.header("Content-Type") ?? "image/jpeg")
    }

    func markPlayed(itemID: String) async throws {
        var request = request(url("UserPlayedItems/\(itemID)", query: ["userId": try await userID()]))
        request.httpMethod = "POST"
        let result = try await transport(request)
        guard result.status == 200 || result.status == 204 else { throw JellyfinError.httpStatus(result.status) }
    }

    func setFavorite(itemID: String, favorite: Bool) async throws {
        var change = request(url("Users/\(try await userID())/FavoriteItems/\(itemID)"))
        change.httpMethod = favorite ? "POST" : "DELETE"
        let result = try await transport(change)
        guard result.status == 200 || result.status == 204 else { throw JellyfinError.httpStatus(result.status) }
    }

    func reportPlayback(itemID: String, event: OnDemandPlaybackEvent) async throws {
        guard source != .saved || configuration.userID != nil else { throw JellyfinError.playbackUserRequired }
        let path: String
        switch event.kind {
        case .started: path = "Sessions/Playing"
        case .progress: path = "Sessions/Playing/Progress"
        case .stopped: path = "Sessions/Playing/Stopped"
        }
        var report = request(url(path))
        report.httpMethod = "POST"
        report.setValue("MediaBrowser Client=\"PrimeTime\", Device=\"PrimeTime Server\", DeviceId=\"primetime-server\", Version=\"0.5\", Token=\"\(configuration.apiKey)\"",
                        forHTTPHeaderField: "Authorization")
        report.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = [
            "ItemId": itemID, "MediaSourceId": itemID, "PlayMethod": "DirectPlay",
            "CanSeek": true, "PositionTicks": max(0, event.positionTicks), "IsPaused": event.paused,
            "PlayedToCompletion": event.ended,
        ]
        if let sessionID = event.sessionID { body["PlaySessionId"] = sessionID }
        report.httpBody = try JSONSerialization.data(withJSONObject: body)
        let result = try await transport(report)
        guard result.status == 200 || result.status == 204 else { throw JellyfinError.httpStatus(result.status) }

        // Jellyfin accepts session reports made with an API key but does not always project their
        // position onto the selected user's UserData. Update that user explicitly so Resume is durable.
        guard event.kind != .started else { return }
        let user = try await userID()
        let userDataURL = url("Users/\(user)/Items/\(itemID)/UserData")
        let fetched = try await transport(request(userDataURL))
        guard fetched.status == 200,
              var userData = try JSONSerialization.jsonObject(with: fetched.data) as? [String: Any]
        else { throw JellyfinError.httpStatus(fetched.status) }
        if event.ended, userData["Played"] as? Bool != true {
            try await markPlayed(itemID: itemID)
            let refreshed = try await transport(request(userDataURL))
            guard refreshed.status == 200,
                  let latest = try JSONSerialization.jsonObject(with: refreshed.data) as? [String: Any]
            else { throw JellyfinError.httpStatus(refreshed.status) }
            userData = latest
        }
        userData["PlaybackPositionTicks"] = event.ended ? 0 : max(0, event.positionTicks)
        var save = request(userDataURL)
        save.httpMethod = "POST"
        save.setValue("application/json", forHTTPHeaderField: "Content-Type")
        save.httpBody = try JSONSerialization.data(withJSONObject: userData)
        let saved = try await transport(save)
        guard saved.status == 200 || saved.status == 204 else { throw JellyfinError.httpStatus(saved.status) }
    }

    /// Fetches the full item, changes only the edited fields and posts it back, as Jellyfin's own editor does, so
    /// every field PrimeTime doesn't know about is kept.
    func editItem(itemID: String, edits: [MetadataEdit]) async throws {
        try await editItemRecorded(itemID: itemID, edits: edits, expected: nil) { _, _ in }
    }

    /// Reads one item with the API key alone. A playback user is optional (and withdrawn on
    /// private-tuner installs), so only the selected personal-data account is ever named.
    private var singleItemQuery: [String: String] {
        configuration.personalUserID.map { ["userId": $0] } ?? ["enableUserData": "false"]
    }

    func editItemRecorded(itemID: String, edits: [MetadataEdit], expected: MetadataValues?,
                          record: @Sendable (MetadataValues, MetadataValues) throws -> Void) async throws {
        let fetched = try await transport(request(url("Items/\(itemID)", query: singleItemQuery)))
        guard fetched.status == 200 else { throw JellyfinError.httpStatus(fetched.status) }
        guard var item = try JSONSerialization.jsonObject(with: fetched.data) as? [String: Any] else {
            throw JellyfinError.invalidResponse
        }
        let before = MetadataEdit.values(item).filter { key, _ in edits.contains { $0.field.rawValue == key } }
        if let expected, before != expected { throw BatchUndoError.conflict }
        MetadataEdit.apply(edits, to: &item)
        let after = MetadataEdit.values(item).filter { before.keys.contains($0.key) }
        try record(before, after)
        var update = request(url("Items/\(itemID)"))
        update.httpMethod = "POST"
        update.setValue("application/json", forHTTPHeaderField: "Content-Type")
        update.httpBody = try JSONSerialization.data(withJSONObject: item)
        let result = try await transport(update)
        guard result.status == 200 || result.status == 204 else { throw JellyfinError.httpStatus(result.status) }
    }

    func collectionPublishingInfo() async throws -> CollectionPublishingInfo {
        struct Info: Decodable { var Id: String; var Version: String }
        let info = try await get(Info.self, "System/Info/Public")
        // Conservative compatibility policy: only movie/series shelves on known server families.
        // Episode/video entries are reported, never silently converted into whole shows.
        let major = Int(info.Version.split(separator: ".").first ?? "") ?? 0
        guard [10, 11, 12].contains(major), !info.Id.isEmpty else {
            throw PublicationError("Collection publishing has not been verified for this Jellyfin release.")
        }
        return CollectionPublishingInfo(serverID: info.Id, version: info.Version, supportedKinds: ["movie", "series"])
    }

    func mirrorCollection(marker: String, remoteID: String?, title: String, itemIDs: [String]) async throws -> String {
        // A recoverable temporary name closes the create-response-loss window. Normal display names
        // are clean; a provider metadata marker proves ownership before any membership is changed.
        let temporaryName = "PrimeTime pending " + marker
        let key = "PrimeTimeCollection"
        let sets = try await allItems(["recursive": "true", "includeItemTypes": "BoxSet"])
        let owned = sets.filter { $0.providerIDs?[key] == marker || $0.name == temporaryName }
        guard owned.count <= 1 else { throw PublicationError("Multiple Jellyfin mirrors have this ownership marker. Resolve the duplicates before publishing.") }
        if let remoteID, let existing = sets.first(where: { $0.id == remoteID }),
           existing.providerIDs?[key] != marker && existing.name != temporaryName {
            throw PublicationError("The saved Jellyfin collection is no longer owned by PrimeTime.")
        }
        var id = owned.first?.id
        if id == nil {
            var create = request(url("Collections", query: ["name": temporaryName, "isLocked": "true"]))
            create.httpMethod = "POST"
            let result = try await transport(create)
            guard result.status == 200 else { throw JellyfinError.httpStatus(result.status) }
            struct Created: Decodable { var Id: String }
            id = try JSONDecoder().decode(Created.self, from: result.data).Id
        }
        guard let id, !id.isEmpty else { throw JellyfinError.invalidResponse }
        let fetched = try await transport(request(url("Items/\(id)", query: singleItemQuery)))
        guard fetched.status == 200, var metadata = try JSONSerialization.jsonObject(with: fetched.data) as? [String: Any],
              metadata["Type"] as? String == "BoxSet" else { throw JellyfinError.invalidResponse }
        var identifiers = metadata["ProviderIds"] as? [String: String] ?? [:]
        guard identifiers[key] == marker || metadata["Name"] as? String == temporaryName else {
            throw PublicationError("Jellyfin mirror ownership could not be verified.")
        }
        let needsMetadata = identifiers[key] != marker || metadata["Name"] as? String != title + " · PrimeTime" || metadata["IsLocked"] as? Bool != true
        identifiers[key] = marker; metadata["ProviderIds"] = identifiers
        metadata["Name"] = title + " · PrimeTime"; metadata["IsLocked"] = true
        var update = request(url("Items/\(id)")); update.httpMethod = "POST"
        update.setValue("application/json", forHTTPHeaderField: "Content-Type")
        update.httpBody = try JSONSerialization.data(withJSONObject: metadata)
        if needsMetadata {
            let updated = try await transport(update)
            guard [200, 204].contains(updated.status) else { throw JellyfinError.httpStatus(updated.status) }
        }
        let existing = Set(try await allItems(["parentId": id]).map(\.id))
        let desired = Set(itemIDs)
        // Add first; failed adds cannot erase the previous mirror. Batches bound URL length.
        for (method, ids) in [("POST", desired.subtracting(existing).sorted()), ("DELETE", existing.subtracting(desired).sorted())] {
            for start in stride(from: 0, to: ids.count, by: 50) {
                let batch = ids[start..<min(start + 50, ids.count)]
                var change = request(url("Collections/\(id)/Items", query: ["ids": batch.joined(separator: ",")]))
                change.httpMethod = method
                let result = try await transport(change)
                guard [200, 204].contains(result.status) else { throw JellyfinError.httpStatus(result.status) }
            }
        }
        let actual = Set(try await allItems(["parentId": id]).map(\.id))
        guard actual == desired else { throw PublicationError("Jellyfin mirror readback did not match. Retry publishing.") }
        return id
    }

    func webURL(itemID: String) -> URL {
        let base = configuration.baseURL.absoluteString.hasSuffix("/")
            ? configuration.baseURL.absoluteString : configuration.baseURL.absoluteString + "/"
        return URL(string: base + "web/#/details?id=" + itemID) ?? configuration.baseURL
    }
}

// MARK: DTOs (only the fields PrimeTime uses)

private struct JellyfinScheduledTask: Decodable {
    let key: String?
    let state: String?
    let lastExecutionResult: Execution?

    enum CodingKeys: String, CodingKey {
        case key = "Key", state = "State", lastExecutionResult = "LastExecutionResult"
    }

    struct Execution: Decodable {
        let endTimeUTC: String?
        enum CodingKeys: String, CodingKey { case endTimeUTC = "EndTimeUtc" }
    }
}

private struct VirtualFolder: Decodable {
    let itemID: String
    let name: String
    let collectionType: String?
    let locations: [String]?
    enum CodingKeys: String, CodingKey {
        case itemID = "ItemId", name = "Name", collectionType = "CollectionType", locations = "Locations"
    }
}

private struct JellyfinUser: Decodable {
    let id: String
    enum CodingKeys: String, CodingKey { case id = "Id" }
}

struct JellyfinItemPage: Decodable {
    let items: [JellyfinItem]
    let totalRecordCount: Int
    enum CodingKeys: String, CodingKey { case items = "Items", totalRecordCount = "TotalRecordCount" }
}

struct JellyfinItem: Decodable {
    let id: String
    /// Jellyfin can omit or null the name of an item it has not finished identifying.
    let name: String?
    let type: String
    let sortName: String?
    let path: String?
    let overview: String?
    let productionYear: Int?
    let premiereDate: String?
    let officialRating: String?
    let communityRating: Double?
    let criticRating: Double?
    let seriesID: String?
    let seasonID: String?
    let indexNumber: Int?
    let parentIndexNumber: Int?
    let runTimeTicks: Int64?
    let container: String?
    let mediaStreams: [Stream]?
    let mediaSources: [Source]?
    let people: [Person]?
    let genres: [String]?
    let tags: [String]?
    let studios: [NameOnly]?
    let providerIDs: [String: String]?
    let imageTags: [String: String]?
    let dateCreated: String?
    var userData: UserData?

    enum CodingKeys: String, CodingKey {
        case id = "Id", name = "Name", type = "Type", sortName = "SortName", path = "Path", overview = "Overview"
        case productionYear = "ProductionYear", premiereDate = "PremiereDate", officialRating = "OfficialRating"
        case communityRating = "CommunityRating", criticRating = "CriticRating", seriesID = "SeriesId"
        case seasonID = "SeasonId", indexNumber = "IndexNumber", parentIndexNumber = "ParentIndexNumber"
        case runTimeTicks = "RunTimeTicks", container = "Container", mediaStreams = "MediaStreams"
        case mediaSources = "MediaSources", people = "People", genres = "Genres", tags = "Tags", studios = "Studios"
        case providerIDs = "ProviderIds", imageTags = "ImageTags", dateCreated = "DateCreated", userData = "UserData"
    }

    struct Stream: Decodable {
        let type: String
        let codec: String?
        let codecTag: String?
        let profile: String?
        let language: String?
        let title: String?
        let width: Int?
        let height: Int?
        let channels: Int?
        let channelLayout: String?
        let bitRate: Int?
        let isDefault: Bool?
        let isExternal: Bool?
        enum CodingKeys: String, CodingKey {
            case type = "Type", codec = "Codec", codecTag = "CodecTag", profile = "Profile", language = "Language", title = "Title"
            case width = "Width", height = "Height", channels = "Channels", channelLayout = "ChannelLayout"
            case bitRate = "BitRate", isDefault = "IsDefault", isExternal = "IsExternal"
        }
    }

    struct Source: Decodable {
        let size: Int64?
        let container: String?
        enum CodingKeys: String, CodingKey { case size = "Size", container = "Container" }
    }

    struct NameOnly: Decodable {
        let name: String?
        enum CodingKeys: String, CodingKey { case name = "Name" }
    }

    struct Person: Decodable {
        let name: String?
        let role: String?
        let type: String?
        enum CodingKeys: String, CodingKey { case name = "Name", role = "Role", type = "Type" }
    }

    struct UserData: Decodable {
        let played: Bool?
        let isFavorite: Bool?
        let playCount: Int?
        let playbackPositionTicks: Int64?
        let lastPlayedDate: String?
        enum CodingKeys: String, CodingKey {
            case played = "Played", isFavorite = "IsFavorite", playCount = "PlayCount"
            case playbackPositionTicks = "PlaybackPositionTicks", lastPlayedDate = "LastPlayedDate"
        }
    }

    /// The item's name, or a stand-in when Jellyfin has none: "Season 2", "Episode 5", the file name or "Untitled".
    private func displayTitle(_ kind: ProviderItemKind) -> String {
        if let name, !name.trimmingCharacters(in: .whitespaces).isEmpty { return name }
        if kind == .season, let indexNumber { return indexNumber == 0 ? "Specials" : "Season \(indexNumber)" }
        if kind == .episode, let indexNumber { return "Episode \(indexNumber)" }
        if let path, case let file = ((path as NSString).lastPathComponent as NSString).deletingPathExtension, !file.isEmpty {
            return file
        }
        return "Untitled"
    }

    var providerItem: ProviderItem? {
        let kind: ProviderItemKind
        switch type {
        case "Movie": kind = .movie
        case "Series": kind = .series
        case "Season": kind = .season
        case "Episode": kind = .episode
        case "Video", "MusicVideo": kind = .video
        default: return nil
        }
        // Some NFO writers put a full date (20221026) in the year field.
        let year = productionYear.map { $0 > 9999 ? Int(String($0).prefix(4)) ?? $0 : $0 }
        return ProviderItem(
            id: id, kind: kind, title: displayTitle(kind), sortTitle: sortName, path: path, overview: overview, year: year,
            premiereDate: premiereDate, officialRating: officialRating, communityRating: communityRating,
            criticRating: criticRating,
            seriesID: kind == .episode || kind == .season ? seriesID : nil,
            seasonID: kind == .episode ? seasonID : nil,
            seasonNumber: kind == .episode ? parentIndexNumber : (kind == .season ? indexNumber : nil),
            episodeNumber: kind == .episode ? indexNumber : nil,
            runtimeTicks: runTimeTicks, fileSize: mediaSources?.first?.size,
            container: mediaSources?.first?.container ?? container,
            streams: (mediaStreams ?? []).filter { $0.isExternal != true }.map {
                ProviderStream(type: $0.type, codec: $0.codec, codecTag: $0.codecTag, profile: $0.profile, language: $0.language,
                               title: $0.title, width: $0.width, height: $0.height, channels: $0.channels,
                               channelLayout: $0.channelLayout, bitRate: $0.bitRate, isDefault: $0.isDefault ?? false)
            },
            people: (people ?? []).compactMap { person in
                person.name.flatMap { $0.isEmpty ? nil : ProviderPerson(name: $0, role: person.role, type: person.type ?? "Unknown") }
            },
            genres: genres ?? [], tags: tags ?? [], studios: (studios ?? []).compactMap(\.name), providerIDs: providerIDs ?? [:],
            imageTag: imageTags?["Primary"], dateAdded: dateCreated,
            userData: ProviderUserData(
                played: userData?.played ?? false, favorite: userData?.isFavorite ?? false,
                playCount: userData?.playCount ?? 0, positionTicks: userData?.playbackPositionTicks ?? 0,
                lastPlayed: userData?.lastPlayedDate))
    }
}

private final class PlaybackAccess: @unchecked Sendable {
    private let lock = NSLock()
    private var until = Date.distantPast
    var valid: Bool { lock.lock(); defer { lock.unlock() }; return until > Date() }
    func set(_ valid: Bool) {
        lock.lock(); defer { lock.unlock() }
        until = valid ? Date().addingTimeInterval(300) : .distantPast
    }
}
