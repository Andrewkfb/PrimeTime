import Foundation
import Hummingbird

/// One change applied to many items: set, add or remove genres, tags or studios, or set or clear the
/// content rating. Jellyfin stays the owner of metadata; PrimeTime sends the change through its API.
struct MetadataEdit: Codable, Sendable, Equatable {
    enum Field: String, Codable, Sendable { case genres, tags, studios, officialRating }

    var field: Field
    /// set, add, remove or clear
    var op: String
    var values: [String]

    /// The list after this edit. Matching ignores case; added values keep their spelling.
    func apply(to list: [String]) -> [String] {
        let cleaned = values.map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        switch op {
        case "set": return dedupe(cleaned)
        case "add": return dedupe(list + cleaned)
        case "remove":
            let drop = Set(cleaned.map { $0.lowercased() })
            return list.filter { !drop.contains($0.lowercased()) }
        case "clear": return []
        default: return list
        }
    }

    private func dedupe(_ list: [String]) -> [String] {
        var seen: Set<String> = []
        return list.filter { seen.insert($0.lowercased()).inserted }
    }

    var isValid: Bool {
        switch field {
        case .officialRating: return op == "clear" || (op == "set" && values.count == 1)
        default: return ["set", "add", "remove", "clear"].contains(op) && (op == "clear" || !values.isEmpty)
        }
    }

    /// Applies the edits to an item's metadata as Jellyfin returns it (`Genres`, `Tags`, `Studios`, `OfficialRating`).
    static func apply(_ edits: [MetadataEdit], to item: inout [String: Any]) {
        for edit in edits {
            switch edit.field {
            case .genres: item["Genres"] = edit.apply(to: item["Genres"] as? [String] ?? [])
            case .tags: item["Tags"] = edit.apply(to: item["Tags"] as? [String] ?? [])
            case .studios:
                let names = (item["Studios"] as? [[String: Any]] ?? []).compactMap { $0["Name"] as? String }
                item["Studios"] = edit.apply(to: names).map { ["Name": $0] }
            case .officialRating:
                if edit.op == "clear" { item["OfficialRating"] = NSNull() } else { item["OfficialRating"] = edit.values.first }
            }
        }
    }
}

struct BatchRequest: Codable {
    var itemIDs: [Int]
    var edits: [MetadataEdit]
    /// Omitted or false previews the change.
    var apply: Bool?
}

struct BatchItem: Codable, Sendable {
    var id: Int
    var title: String
    var kind: String
    var before: [String: [String]]
    var after: [String: [String]]
    var changed: Bool
    var error: String?
}

struct BatchResult: ResponseCodable {
    var items: [BatchItem]
    var applied: Bool
    var changed: Int
    var failed: Int
    var batchID: String? = nil
}

func addBatchRoutes(_ api: RouterGroup<BasicRequestContext>, services: AppServices) {
    let db = services.db

    // Preview, then apply: each item is fetched from Jellyfin, changed and saved back, then re-synced.
    api.post("library/batch") { request, context -> BatchResult in
        let body = try await request.decode(as: BatchRequest.self, context: context)
        guard !body.itemIDs.isEmpty, body.itemIDs.count <= 500 else {
            throw HTTPError(.badRequest, message: "Pick between 1 and 500 items.")
        }
        guard !body.edits.isEmpty, body.edits.allSatisfy(\.isValid) else {
            throw HTTPError(.badRequest, message: "Each change needs a field, an action and (except for Clear) a value.")
        }
        let decoder = JSONDecoder()
        func list(_ text: String?) -> [String] {
            text.flatMap { try? decoder.decode([String].self, from: Data($0.utf8)) } ?? []
        }
        var items: [(BatchItem, String)] = []
        for id in Array(Set(body.itemIDs)).sorted() {
            guard let row = try db.query("""
                SELECT id, title, kind, provider_id, genres, tags, studios, official_rating FROM items
                WHERE id = ? AND missing = 0 AND kind IN ('movie', 'series', 'episode', 'video')
                """, id).first else { continue }
            var before: [String: [String]] = [
                "genres": list(row.string("genres")), "tags": list(row.string("tags")), "studios": list(row.string("studios")),
                "officialRating": row.string("official_rating").map { [$0] } ?? [],
            ]
            var after = before
            for edit in body.edits { after[edit.field.rawValue] = edit.apply(to: after[edit.field.rawValue] ?? []) }
            let touched = Set(body.edits.map(\.field.rawValue))
            before = before.filter { touched.contains($0.key) }
            after = after.filter { touched.contains($0.key) }
            items.append((BatchItem(id: id, title: row.string("title") ?? "", kind: row.string("kind") ?? "", before: before, after: after,
                                    changed: before != after, error: nil), row.string("provider_id") ?? ""))
        }
        guard body.apply == true else {
            let list = items.map(\.0)
            return BatchResult(items: list, applied: false, changed: list.filter(\.changed).count, failed: 0)
        }
        let provider = try requireProvider(services.provider)
        let result = try await services.batchEditor.apply(items, edits: body.edits, provider: provider)
        await services.sync.enqueueChanges(changed: items.map(\.1), removed: [], delay: .zero)
        await services.sync.flushChanges()
        services.log?.record(.batch, outcome: result.failed == 0 ? .succeeded : .failed)
        return result
    }
    api.get("library/batches") { _, _ in
        RecentBatches(batches: try await services.batchEditor.recent())
    }
    api.post("library/batches/:id/revert") { _, context -> BatchResult in
        let batch = try context.parameters.require("id", as: String.self)
        let result = try await services.batchEditor.revert(batch, provider: requireProvider(services.provider))
        let ids = try db.query("SELECT provider_id FROM metadata_undo WHERE batch_id = ?", batch).compactMap { $0.string("provider_id") }
        await services.sync.enqueueChanges(changed: ids, removed: [], delay: .zero)
        await services.sync.flushChanges()
        services.log?.record(.batch, outcome: result.failed == 0 ? .succeeded : .failed)
        return result
    }
}
