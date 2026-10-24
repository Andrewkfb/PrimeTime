import Foundation
import Hummingbird

typealias MetadataValues = [String: [String]]

enum BatchUndoError: Error { case conflict, busy }

extension ProviderItem {
    var metadataValues: MetadataValues {
        ["genres": genres, "tags": tags, "studios": studios, "officialRating": officialRating.map { [$0] } ?? []]
    }
}

extension MetadataEdit {
    static func values(_ item: [String: Any]) -> MetadataValues {
        ["genres": item["Genres"] as? [String] ?? [], "tags": item["Tags"] as? [String] ?? [],
         "studios": (item["Studios"] as? [[String: Any]] ?? []).compactMap { $0["Name"] as? String },
         "officialRating": (item["OfficialRating"] as? String).map { [$0] } ?? []]
    }
}

extension LibraryProvider {
    func editItemRecorded(itemID: String, edits: [MetadataEdit], expected: MetadataValues?,
                          record: @Sendable (MetadataValues, MetadataValues) throws -> Void) async throws {
        guard let item = try await items(ids: [itemID]).first else { throw JellyfinError.invalidResponse }
        let before = item.metadataValues.filter { key, _ in edits.contains { $0.field.rawValue == key } }
        if let expected, before != expected { throw BatchUndoError.conflict }
        var after = before
        for edit in edits { after[edit.field.rawValue] = edit.apply(to: after[edit.field.rawValue] ?? []) }
        try record(before, after)
        try await editItem(itemID: itemID, edits: edits)
    }
}

struct RecentBatch: Codable, Sendable {
    var id: String
    var createdAt: String
    var remaining: Int
}
struct RecentBatches: ResponseCodable { var batches: [RecentBatch] }

/// Serialize apply and revert across requests. Provider writes remain outside SQLite transactions.
actor BatchEditor {
    let db: Database
    private var busy = false
    init(db: Database) { self.db = db }

    func apply(_ items: [(BatchItem, String)], edits: [MetadataEdit], provider: any LibraryProvider) async throws -> BatchResult {
        guard !busy else { throw HTTPError(.conflict, message: "Another metadata batch is running.") }
        busy = true; defer { busy = false }
        let batch = UUID().uuidString
        try db.run("INSERT INTO metadata_batches (id, created_at) VALUES (?, ?)", batch, isoNow())
        var results: [BatchItem] = []
        for (item, providerID) in items {
            var result = item
            do {
                let db = db
                try await provider.editItemRecorded(itemID: providerID, edits: edits, expected: nil) { before, after in
                    // Durable intent before the network write. Pending survives a disconnect or crash.
                    try db.run("INSERT INTO metadata_undo (batch_id, item_id, provider_id, before_json, after_json) VALUES (?, ?, ?, ?, ?)",
                               batch, item.id, providerID, String(decoding: JSONEncoder().encode(before), as: UTF8.self),
                               String(decoding: JSONEncoder().encode(after), as: UTF8.self))
                }
                try db.run("UPDATE metadata_undo SET status = 'applied' WHERE batch_id = ? AND item_id = ?", batch, item.id)
                if let row = try db.query("SELECT before_json, after_json FROM metadata_undo WHERE batch_id = ? AND item_id = ?", batch, item.id).first {
                    result.before = try decode(row.string("before_json")!)
                    result.after = try decode(row.string("after_json")!)
                    result.changed = result.before != result.after
                }
            } catch { result.error = "Save failed or its result is uncertain. Revert is available for recorded items." }
            results.append(result)
        }
        return BatchResult(items: results, applied: true, changed: results.filter { $0.error == nil && $0.changed }.count,
                           failed: results.filter { $0.error != nil }.count, batchID: batch)
    }

    func recent() throws -> [RecentBatch] {
        try db.query("""
            SELECT b.id, b.created_at, SUM(CASE WHEN u.status != 'reverted' THEN 1 ELSE 0 END) AS remaining
            FROM metadata_batches b JOIN metadata_undo u ON u.batch_id = b.id
            GROUP BY b.id ORDER BY b.created_at DESC LIMIT 20
            """).map { RecentBatch(id: $0.string("id")!, createdAt: $0.string("created_at")!, remaining: $0.int("remaining") ?? 0) }
    }

    func revert(_ batch: String, provider: any LibraryProvider) async throws -> BatchResult {
        guard !busy else { throw HTTPError(.conflict, message: "Another metadata batch is running.") }
        busy = true; defer { busy = false }
        let rows = try db.query("SELECT * FROM metadata_undo WHERE batch_id = ? AND status != 'reverted'", batch)
        guard !rows.isEmpty else { throw HTTPError(.notFound, message: "No remaining items in this batch.") }
        var results: [BatchItem] = []
        for row in rows {
            let id = row.int("item_id")!, providerID = row.string("provider_id")!
            let before = try decode(row.string("before_json")!), after = try decode(row.string("after_json")!)
            var result = BatchItem(id: id, title: "Item \(id)", kind: "", before: after, after: before, changed: true)
            do {
                let edits = before.sorted { $0.key < $1.key }.map {
                    MetadataEdit(field: MetadataEdit.Field(rawValue: $0.key)!, op: $0.value.isEmpty ? "clear" : "set", values: $0.value)
                }
                let current = try await provider.items(ids: [providerID]).first?.metadataValues.filter { before.keys.contains($0.key) }
                if current != before {
                    try await provider.editItemRecorded(itemID: providerID, edits: edits, expected: after) { _, _ in }
                }
                try db.run("UPDATE metadata_undo SET status = 'reverted' WHERE batch_id = ? AND item_id = ?", batch, id)
            } catch BatchUndoError.conflict {
                result.error = "Metadata changed since this batch. Revert skipped it to preserve the newer edit."
            } catch { result.error = "Jellyfin couldn't revert this item. Retry when available." }
            results.append(result)
        }
        return BatchResult(items: results, applied: true, changed: results.filter { $0.error == nil }.count,
                           failed: results.filter { $0.error != nil }.count, batchID: batch)
    }

    private func decode(_ json: String) throws -> MetadataValues { try JSONDecoder().decode(MetadataValues.self, from: Data(json.utf8)) }
}
