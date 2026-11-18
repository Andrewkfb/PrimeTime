import Foundation
import Hummingbird
import NIOCore
import PrimeTimeCore

struct JellyfinCollectionInfo: Codable, Sendable {
    var id: Int
    var title: String
    var count: Int
    var providerID: String
}

struct CollectionList: ResponseCodable {
    var collections: [CollectionSummary]
    var jellyfin: [JellyfinCollectionInfo]
}

struct JellyfinCollectionDetail: ResponseCodable {
    var id: Int
    var title: String
    var webURL: String?
    var items: [CollectionItemInfo]
    var usedBy: [UsedByChannel]
}

struct CollectionDeleted: ResponseCodable { var channels: [Int] }

/// Collection previews for drafts: an unsaved new collection (no ID) or edits to a saved one.
struct CollectionPreviewRequest: Codable {
    var id: Int?
    var draft: CollectionDraft
}

func addCollectionRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db
    let store = CollectionStore(db: db)
    let channels = ChannelStore(db: db)
    let playout = services.playout

    @Sendable func detail(_ id: Int) throws -> CollectionDetail {
        guard let detail = try store.detail(id: id, index: try RuleIndex.load(db)) else { throw HTTPError(.notFound) }
        return detail
    }

    /// Channels that use the collection get a new playout from the end of their current airing.
    @Sendable func rebuildUsers(_ id: Int) async throws {
        let ids = try store.usedBy(kind: .primeCollection, refID: id).map(\.id)
        if !ids.isEmpty { try await playout.rebuild(channelIDs: ids) }
    }

    api.get("collections") { _, _ -> CollectionList in
        let jellyfin = try db.query("""
            SELECT c.id, c.title, c.provider_id, (SELECT COUNT(*) FROM provider_collection_items m WHERE m.collection_id = c.id) AS n
            FROM provider_collections c WHERE c.missing = 0 ORDER BY c.sort_title
            """).map { JellyfinCollectionInfo(id: $0.int("id")!, title: $0.string("title")!, count: $0.int("n") ?? 0,
                                               providerID: $0.string("provider_id") ?? "") }
        return CollectionList(collections: try store.summaries(index: try RuleIndex.load(db)), jellyfin: jellyfin)
    }

    api.post("collections") { request, context -> CollectionDetail in
        let draft = try await request.decode(as: CollectionDraft.self, context: context)
        let id = try collectionError { try db.transaction { try store.create(draft, now: isoNow()) } }
        return try detail(id)
    }

    api.post("collections/preview") { request, context -> CollectionDetail in
        let body = try await request.decode(as: CollectionPreviewRequest.self, context: context)
        let image = try body.id.flatMap { try store.imageFile(id: $0) }
        return try store.detail(id: body.id ?? 0, draft: body.draft, index: try RuleIndex.load(db), imageFile: image, updatedAt: "")
    }

    api.get("collections/:id") { _, context -> CollectionDetail in
        try detail(try context.parameters.require("id", as: Int.self))
    }

    api.put("collections/:id") { request, context -> CollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        let draft = try await request.decode(as: CollectionDraft.self, context: context)
        try collectionError { try db.transaction { try store.update(id: id, draft, now: isoNow()) } }
        try await rebuildUsers(id)
        await services.publisher.refresh(id)
        return try detail(id)
    }

    api.delete("collections/:id") { _, context -> CollectionDeleted in
        let id = try context.parameters.require("id", as: Int.self)
        guard try store.draft(id: id) != nil else { throw HTTPError(.notFound) }
        try await services.publisher.prepareDelete(id)
        let affected = try db.withLock {
            let previous = try store.imageFile(id: id)
            let affected = try db.transaction { try store.delete(id: id) }
            try Artwork.remove(previous, folder: "images", directory: services.configDirectory, db: db)
            return affected
        }
        if !affected.isEmpty { try await playout.rebuild(channelIDs: affected) }
        return CollectionDeleted(channels: affected)
    }

    api.post("collections/:id/duplicate") { _, context -> CollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        guard var draft = try store.draft(id: id) else { throw HTTPError(.notFound) }
        draft.title = String((draft.title + " (copy)").prefix(80))
        draft.sortName = draft.sortName.map { $0 + " (copy)" }
        let copy = try db.transaction { try store.create(draft, now: isoNow()) }
        return try detail(copy)
    }

    // A PrimeTime copy of a Jellyfin collection: its members in Jellyfin's order, sorted by hand.
    api.post("collections/from-jellyfin/:id") { _, context -> CollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        guard let row = try db.query("SELECT title FROM provider_collections WHERE id = ?", id).first else { throw HTTPError(.notFound) }
        var draft = CollectionDraft(title: row.string("title") ?? "Collection")
        draft.ruleTypes = [.movie]
        draft.entries = try db.query("""
            SELECT i.id, i.kind FROM provider_collection_items c JOIN items i ON i.id = c.item_id
            WHERE c.collection_id = ? ORDER BY c.position
            """, id).compactMap { member in
            guard let kind = EntryKind(rawValue: member.string("kind") ?? "") else { return nil }
            return CollectionEntry(kind: kind, refID: member.int("id")!)
        }
        let copy = try db.transaction { try store.create(draft, now: isoNow()) }
        return try detail(copy)
    }

    api.get("jellyfin-collections/:id") { _, context -> JellyfinCollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        guard let row = try db.query("SELECT title, provider_id FROM provider_collections WHERE id = ?", id).first else {
            throw HTTPError(.notFound)
        }
        let index = try RuleIndex.load(db)
        let members = try db.query("SELECT item_id FROM provider_collection_items WHERE collection_id = ? ORDER BY position", id)
        var draft = CollectionDraft(title: row.string("title") ?? "")
        draft.entries = members.compactMap { member in
            index.item(member.int("item_id")!).map { CollectionEntry(kind: CollectionStore.entryKind($0), refID: $0.id) }
        }
        let resolved = try store.detail(id: 0, draft: draft, index: index, imageFile: nil, updatedAt: "")
        return JellyfinCollectionDetail(
            id: id, title: draft.title, webURL: row.string("provider_id").flatMap { services.provider?.webURL(itemID: $0).absoluteString },
            items: resolved.items, usedBy: try store.usedBy(kind: .collection, refID: id))
    }

    // MARK: Channels from collections

    struct ChannelFromCollection: Codable { var kind: EntryKind }

    // Picks the next free number and an order: in order for play-in-order, custom-sorted, TV or video
    // collections, Random for sorted movie shelves.
    api.post("collections/:id/channel") { request, context -> ChannelDetail in
        let id = try context.parameters.require("id", as: Int.self)
        let kind = (try? await request.decode(as: ChannelFromCollection.self, context: context))?.kind ?? .primeCollection
        let title: String
        var order = OrderMode.custom
        if kind == .collection {
            guard let row = try db.query("SELECT title FROM provider_collections WHERE id = ?", id).first else { throw HTTPError(.notFound) }
            title = row.string("title") ?? "Collection"
        } else {
            guard let draft = try store.draft(id: id), let summary = try store.summary(id: id, index: try RuleIndex.load(db)) else {
                throw HTTPError(.notFound)
            }
            title = draft.title
            if draft.playback != "order", draft.sortBy != .custom, summary.type == "movie" { order = .random }
        }
        let channel = ChannelDraft(name: title, orderMode: order, entries: [ChannelEntry(kind: kind, refID: id)])
        let channelID = try collectionError { try db.transaction { try channels.create(channel, now: isoNow()) } }
        try await playout.rebuild(channelID: channelID)
        guard let detail = try channels.detail(id: channelID, seedDay: await playout.today()) else { throw HTTPError(.notFound) }
        return detail
    }

    // MARK: Images

    api.get("collections/:id/image") { _, context -> Response in
        let id = try context.parameters.require("id", as: Int.self)
        guard let file = try store.imageFile(id: id),
              let data = FileManager.default.contents(atPath: services.imagePath(file)) else { throw HTTPError(.notFound) }
        var headers = HTTPFields()
        headers[.contentType] = CollectionStore.imageTypes.first { file.hasSuffix("." + $0.value) }?.key ?? "image/jpeg"
        headers[.cacheControl] = "max-age=604800"
        return Response(status: .ok, headers: headers, body: .init(byteBuffer: ByteBuffer(bytes: data)))
    }

    api.put("collections/:id/image") { request, context -> CollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        guard try store.draft(id: id) != nil else { throw HTTPError(.notFound) }
        let type = request.headers[.contentType]?.split(separator: ";").first.map { String($0).lowercased() } ?? ""
        guard let ext = CollectionStore.imageTypes[type] else {
            throw HTTPError(.unsupportedMediaType, message: "Collection images can be PNG, JPEG or WebP.")
        }
        let body = try await request.body.collect(upTo: CollectionStore.maxImageBytes + 1)
        guard body.readableBytes <= CollectionStore.maxImageBytes else { throw HTTPError(.contentTooLarge, message: "Images can be up to 4 MB.") }
        guard body.readableBytes > 0 else { throw HTTPError(.badRequest, message: "The image is empty.") }
        return try db.withLock {
        guard try store.draft(id: id) != nil else { throw HTTPError(.notFound) }
        try Artwork.replace(data: Data(buffer: body), prefix: "collection-\(id)", ext: ext, folder: "images",
                            directory: services.configDirectory, db: db, current: { try store.imageFile(id: id) },
                            save: { try store.setImageFile(id: id, $0, now: isoNow()) })
        return try detail(id)
        }
    }

    api.delete("collections/:id/image") { _, context -> CollectionDetail in
        let id = try context.parameters.require("id", as: Int.self)
        return try db.withLock {
            let previous = try store.imageFile(id: id)
            try store.setImageFile(id: id, nil, now: isoNow())
            let result = try detail(id)
            try Artwork.remove(previous, folder: "images", directory: services.configDirectory, db: db)
            return result
        }
    }
}

/// Validation errors as 400s with their message.
func collectionError<T>(_ body: () throws -> T) throws -> T {
    do { return try body() } catch { throw channelError(error) }
}
