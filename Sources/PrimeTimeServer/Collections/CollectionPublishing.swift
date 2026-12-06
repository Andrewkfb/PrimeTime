import Foundation
import Hummingbird

struct PublicationError: Error {
    let description: String
    init(_ description: String) { self.description = description }
}

struct PublicationStatus: ResponseCodable, Sendable {
    var enabled: Bool
    var lastPublished: String?
    var message: String
}

/// Serializes writes to each owned mirror, coalescing changes made while provider requests await.
actor CollectionPublisher {
    let db: Database
    let provider: (any LibraryProvider)?
    private var busy: Set<Int> = []
    private var pending: Set<Int> = []
    init(db: Database, provider: (any LibraryProvider)?) { self.db = db; self.provider = provider }

    func status(_ id: Int) throws -> PublicationStatus {
        let row = try db.query("SELECT * FROM collection_publications WHERE collection_id = ?", id).first
        return PublicationStatus(enabled: row?.bool("enabled") ?? false,
                                 lastPublished: row?.string("last_published"), message: row?.string("message") ?? "Not published")
    }

    func configure(_ id: Int, enabled: Bool) async throws -> PublicationStatus {
        guard !busy.contains(id) else { throw HTTPError(.conflict, message: "Publishing is in progress. Try again when it finishes.") }
        guard let draft = try CollectionStore(db: db).draft(id: id) else { throw HTTPError(.notFound) }
        if enabled {
            guard draft.rule != nil else { throw HTTPError(.badRequest, message: "Save a Smart Rule before publishing this collection.") }
            _ = try requireProvider(provider)
            try db.run("INSERT OR IGNORE INTO collection_publications (collection_id, marker) VALUES (?, ?)", id, UUID().uuidString.lowercased())
        }
        try db.run("UPDATE collection_publications SET enabled = ?, message = ? WHERE collection_id = ?", enabled,
                   enabled ? "Publishing…" : "Publishing stopped. The Jellyfin copy is retained.", id)
        if enabled { await refresh(id) }
        return try status(id)
    }

    /// Stop before deleting the local source; never delete provider data implicitly.
    func prepareDelete(_ id: Int) throws {
        guard !busy.contains(id) else { throw HTTPError(.conflict, message: "Publishing is in progress. Retry deletion after it finishes.") }
        try db.run("UPDATE collection_publications SET enabled = 0 WHERE collection_id = ?", id)
    }

    func refreshAll() async {
        let ids = (try? db.query("SELECT collection_id FROM collection_publications WHERE enabled = 1").compactMap { $0.int("collection_id") }) ?? []
        for id in ids { await refresh(id) }
    }

    func refresh(_ id: Int) async {
        if busy.contains(id) { pending.insert(id); return }
        busy.insert(id)
        defer { busy.remove(id) }
        repeat {
            pending.remove(id)
            do { try await publish(id) }
            catch {
                // Arbitrary provider/transport descriptions can contain credentials.
                let message = (error as? PublicationError)?.description ?? "Publishing failed. Check Jellyfin availability and permissions, then retry."
                _ = try? db.run("UPDATE collection_publications SET message = ? WHERE collection_id = ?", message, id)
            }
        } while pending.contains(id)
    }

    private func publish(_ id: Int) async throws {
        guard let provider,
              let publication = try db.query("SELECT * FROM collection_publications WHERE collection_id = ? AND enabled = 1", id).first else { return }
        let info = try await provider.collectionPublishingInfo()
        if let saved = publication.string("server_id"), saved != info.serverID {
            throw PublicationError("Jellyfin server identity changed. Restore the original provider before refreshing this mirror.")
        }
        // Persist identity before the first external write, including failure/retry cases.
        try db.run("UPDATE collection_publications SET server_id = ? WHERE collection_id = ?", info.serverID, id)
        let store = CollectionStore(db: db)
        guard let draft = try store.draft(id: id), let rule = draft.rule else {
            try db.run("UPDATE collection_publications SET enabled = 0, message = 'Smart Rule removed. The Jellyfin copy is retained.' WHERE collection_id = ?", id)
            return
        }
        if let legacy = draft.legacy {
            // Never mirror an empty shelf for a removed Watched filter or sort that has no saved result.
            guard legacy.snapshot != nil else {
                try db.run("UPDATE collection_publications SET message = ? WHERE collection_id = ?", RetiredSettingsStatus(legacy).message, id)
                return
            }
        } else {
            _ = try RuleExpression.node(for: rule)
        }
        let index = try RuleIndex.load(db)
        let entries = store.resolve(draft, index: index)
        var ids: Set<String> = [], unsupported: [String: Int] = [:]
        for resolved in entries {
            let entry = resolved.entry
            guard info.supportedKinds.contains(entry.kind.rawValue),
                  let item = index.item(entry.refID),
                  let row = try db.query("SELECT provider_id FROM items WHERE id = ? AND missing = 0", item.id).first,
                  let providerID = row.string("provider_id") else {
                unsupported[entry.kind.rawValue, default: 0] += 1; continue
            }
            ids.insert(providerID)
        }
        let remote = try await provider.mirrorCollection(marker: publication.string("marker")!, remoteID: publication.string("remote_id"),
                                                        title: draft.title, itemIDs: ids.sorted())
        let skipped = unsupported.keys.sorted().map { "\(unsupported[$0]!) \($0)" }.joined(separator: ", ")
        let message = "Published \(ids.count) items to Jellyfin \(info.version)." + (skipped.isEmpty ? "" : " Unsupported or unavailable entries omitted: \(skipped).")
        try db.run("UPDATE collection_publications SET remote_id = ?, last_published = ?, message = ? WHERE collection_id = ?", remote, isoNow(), message, id)
    }
}

func addPublicationRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    api.get("collections/:id/publication") { _, context -> PublicationStatus in
        let id = try context.parameters.require("id", as: Int.self)
        guard try CollectionStore(db: services.db).draft(id: id) != nil else { throw HTTPError(.notFound) }
        return try await services.publisher.status(id)
    }
    struct Configure: Decodable { var enabled: Bool }
    api.put("collections/:id/publication") { request, context -> PublicationStatus in
        let body = try await request.decode(as: Configure.self, context: context)
        return try await services.publisher.configure(context.parameters.require("id", as: Int.self), enabled: body.enabled)
    }
}
