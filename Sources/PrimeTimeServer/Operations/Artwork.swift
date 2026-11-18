import Foundation

/// Managed artwork mutations share the backup lock. Delete only a safe, unreferenced file,
/// after its database reference has changed successfully.
enum Artwork {
    /// Caller holds db.withLock, rechecks that the owner exists, and validates type/size.
    static func replace(data: Data, prefix: String, ext: String, folder: String, directory: String,
                        db: Database, current: () throws -> String?, save: (String) throws -> Void) throws {
        let base = URL(fileURLWithPath: directory).appendingPathComponent(folder)
        try FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        let file = "\(prefix)-\(UUID().uuidString.lowercased()).\(ext)"
        let previous = try current()
        let url = base.appendingPathComponent(file)
        try data.write(to: url, options: .atomic)
        do { try save(file) }
        catch { try? FileManager.default.removeItem(at: url); throw error }
        try remove(previous, folder: folder, directory: directory, db: db)
    }

    static func remove(_ file: String?, folder: String, directory: String, db: Database) throws {
        guard let file, Backups.validPath("\(folder)/\(file)") else { return }
        guard ["logos", "images"].contains(folder) else { return }
        let reference = folder == "logos" ? "channels WHERE logo_file" : "collections WHERE image_file"
        let referenced = try db.query("SELECT id FROM \(reference) = ? LIMIT 1", file)
        guard referenced.isEmpty else { return }
        let base = URL(fileURLWithPath: directory).appendingPathComponent(folder)
        guard (try? base.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) != true else { return }
        // Cleanup is best effort; a filesystem failure must not turn a successful mutation into
        // a failed API response. An existing backup already holds its own copy of the bytes.
        try? FileManager.default.removeItem(at: base.appendingPathComponent(file))
    }
}
