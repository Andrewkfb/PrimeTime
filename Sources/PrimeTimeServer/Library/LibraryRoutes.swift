import Foundation
import Hummingbird
import NIOCore
import PrimeTimeCore

struct ConnectionTest: ResponseCodable {
    enum Failure: String, Codable { case credentials, unreachable, userRequired }
    var ok: Bool
    var libraries: [MediaLibrary]
    var message: String?
    var failure: Failure? = nil
}

struct WebhookEvent: Decodable {
    var notificationType: String?
    var itemID: String?
    enum CodingKeys: String, CodingKey { case notificationType = "NotificationType", itemID = "ItemId" }
}

struct WebhookAccepted: ResponseCodable {
    var accepted: Int
}

func addLibraryRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let queries = LibraryQueries(db: services.db)
    let provider = services.provider

    api.get("library") { _, _ -> LibraryOverview in
        LibraryOverview(configured: provider != nil, webhookEnabled: services.webhookSecret != nil,
                        sync: await services.sync.status, counts: try queries.counts(),
                        libraries: try queries.libraries(), genres: try queries.genres())
    }

    api.get("library/test") { _, _ -> ConnectionTest in
        let provider = try requireProvider(provider)
        do {
            let libraries = try await provider.libraries()
            if let jellyfin = provider as? JellyfinClient, !jellyfin.readsMetadataOnly { _ = try await jellyfin.userID() }
            return ConnectionTest(ok: true, libraries: libraries.map(\.mediaLibrary))
        } catch let error as JellyfinError {
            switch error {
            case .userRequired:
                return ConnectionTest(ok: false, libraries: [], message: error.description, failure: .userRequired)
            case .rejected(status: 401, endpoint: _, parameters: _), .rejected(status: 403, endpoint: _, parameters: _):
                return ConnectionTest(ok: false, libraries: [], message: "Jellyfin rejected PrimeTime's API key. Check the key or reconnect.", failure: .credentials)
            default:
                return ConnectionTest(ok: false, libraries: [], message: "Jellyfin connection failed: \(error.description)")
            }
        } catch is URLError {
            return ConnectionTest(ok: false, libraries: [], message: "PrimeTime couldn't reach Jellyfin. Check that it is running and the address is correct.", failure: .unreachable)
        } catch {
            return ConnectionTest(ok: false, libraries: [],
                                  message: "Jellyfin connection failed. Check its address, API key and availability.")
        }
    }

    api.get("library/sync") { _, _ in await services.sync.status }

    api.post("library/sync") { _, _ -> Response in
        _ = try requireProvider(provider)
        guard await services.sync.startFull(trigger: "manual") else {
            throw HTTPError(.conflict, message: "A sync is already running.")
        }
        return Response(status: .accepted)
    }

    // Re-probes every non-faststart file and refreshes stream info.
    api.post("library/recheck") { _, _ -> Response in
        _ = try requireProvider(provider)
        guard await services.sync.startFull(trigger: "recheck", recheck: true) else {
            throw HTTPError(.conflict, message: "A sync is already running.")
        }
        return Response(status: .accepted)
    }

    api.get("library/items") { request, _ -> LibraryPage in
        let query = request.uri.queryParameters
        guard let tab = LibraryTab(rawValue: query["tab"].map(String.init) ?? "movies") else {
            throw HTTPError(.badRequest, message: "Unknown tab.")
        }
        let offset = max(0, query["offset"].flatMap { Int(String($0)) } ?? 0)
        let limit = min(500, max(1, query["limit"].flatMap { Int(String($0)) } ?? 200))
        return try queries.page(tab: tab, search: query["q"].map(String.init), genre: query["genre"].map(String.init),
                                sort: query["sort"].map(String.init), offset: offset, limit: limit)
    }

    let channels = ChannelStore(db: services.db)

    api.get("library/items/:id") { _, context -> ItemDetail in
        guard let id = context.parameters.get("id", as: Int.self), var detail = try queries.item(id: id, provider: provider) else {
            throw HTTPError(.notFound)
        }
        // Channels using the item directly, through its show or through its video group.
        var usedBy = try EntryKind(rawValue: detail.entry.kind).map { try channels.channelsUsing(kind: $0, refID: id) } ?? []
        if let series = detail.seriesID { usedBy += try channels.channelsUsing(kind: .series, refID: series) }
        for group in try services.db.query("SELECT group_id FROM video_group_members WHERE item_id = ?", id).compactMap({ $0.int("group_id") }) {
            usedBy += try channels.channelsUsing(kind: .videoGroup, refID: group)
        }
        detail.usedBy = Array(Set(usedBy)).sorted { naturalLess($0, $1) }
        return detail
    }

    api.get("library/groups/:id") { _, context -> VideoGroupDetail in
        guard let id = context.parameters.get("id", as: Int.self), var detail = try queries.videoGroup(id: id) else {
            throw HTTPError(.notFound)
        }
        detail.usedBy = try channels.channelsUsing(kind: .videoGroup, refID: id)
        return detail
    }

    // Posters are proxied so the browser never needs Jellyfin's address or key.
    api.get("images/items/:id") { request, context -> Response in
        let provider = try requireProvider(provider)
        guard let id = context.parameters.get("id", as: Int.self), let source = try queries.imageSource(itemID: id) else {
            throw HTTPError(.notFound)
        }
        let height = min(1080, max(60, request.uri.queryParameters["h"].flatMap { Int(String($0)) } ?? 360))
        guard let image = try await upstream({ try await provider.image(itemID: source.providerID, tag: source.tag, maxHeight: height) })
        else { throw HTTPError(.notFound) }
        var headers = HTTPFields()
        headers[.contentType] = image.contentType
        // The tag changes when the artwork does, so a tagged image can be cached for long.
        headers[.cacheControl] = source.tag == nil ? "max-age=300" : "max-age=604800"
        return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(bytes: image.data)))
    }

    // Jellyfin Webhook plugin: Generic destination, a request header X-PrimeTime-Secret, and the template
    // {"NotificationType":"{{NotificationType}}","ItemId":"{{ItemId}}"}.
    api.post("hooks/jellyfin") { request, context -> Response in
        guard let secret = services.webhookSecret else {
            throw HTTPError(.notFound, message: "The Jellyfin webhook is disabled. Set PRIMETIME_WEBHOOK_SECRET.")
        }
        guard let sent = request.headers.first(where: { $0.name.canonicalName == "x-primetime-secret" })?.value,
              constantTimeEqual(sent, secret) else {
            throw HTTPError(.unauthorized)
        }
        let body = try await request.body.collect(upTo: 256 * 1024)
        let data = Data(buffer: body)
        let events = (try? JSONDecoder().decode([WebhookEvent].self, from: data))
            ?? (try? JSONDecoder().decode(WebhookEvent.self, from: data)).map { [$0] } ?? []
        var changed: [String] = [], removed: [String] = [], userData: [String] = []
        for event in events {
            guard let id = event.itemID.map(normalizedItemID), !id.isEmpty else { continue }
            if event.notificationType == "ItemDeleted" { removed.append(id) }
            else if event.notificationType == "UserDataSaved" { userData.append(id) }
            else { changed.append(id) }
        }
        if !(changed.isEmpty && removed.isEmpty) {
            await services.sync.enqueueChanges(changed: changed, removed: removed)
        }
        if !userData.isEmpty { await services.sync.enqueueChanges(changed: userData, removed: [], userDataOnly: true) }
        return try WebhookAccepted(accepted: changed.count + removed.count + userData.count).response(from: request, context: context)
    }
}

/// Jellyfin IDs appear with or without dashes; the cache stores the 32-character form.
func normalizedItemID(_ id: String) -> String {
    id.lowercased().filter { $0 != "-" && !$0.isWhitespace }
}

func constantTimeEqual(_ lhs: String, _ rhs: String) -> Bool {
    let a = Array(lhs.utf8), b = Array(rhs.utf8)
    var difference = UInt8(a.count == b.count ? 0 : 1)
    for index in 0..<max(a.count, b.count) {
        difference |= (index < a.count ? a[index] : 0) ^ (index < b.count ? b[index] : 0)
    }
    return difference == 0
}
