import Foundation

/// Retains the original top-level membership/order for existing courses and creates path identities
/// for deeper folders. Run inside the sync/migration transaction, never against provider metadata.
enum VideoHierarchy {
    static func rebuild(_ db: Database, roots rootIDs: Set<Int64>? = nil) throws {
        if rootIDs?.isEmpty == true { return }
        let filter = rootIDs.map { "id IN (" + $0.sorted().map(String.init).joined(separator: ",") + ")" }
            ?? "id IN (SELECT DISTINCT video_group_id FROM items)"
        let roots = try db.query("SELECT * FROM video_groups WHERE \(filter)")
        for root in roots {
            guard let path = root.string("path"), let library = root.int("library_id") else { continue }
            let videos = try db.query("SELECT path FROM items WHERE video_group_id = ? AND missing = 0", root.int("id"))
            for video in videos {
                guard let file = video.string("path"), file.hasPrefix(path + "/") else { continue }
                let folders = file.dropFirst(path.count + 1).split(separator: "/").dropLast()
                var parent = root.int("id")!, folderPath = path
                for folder in folders {
                    folderPath += "/" + folder
                    try db.run("INSERT OR IGNORE INTO video_groups (library_id, name, path, parent_id, root_id) VALUES (?, ?, ?, ?, ?)",
                               library, String(folder), folderPath, parent, root.int("id"))
                    try db.run("UPDATE video_groups SET parent_id = ?, root_id = ?, missing = 0 WHERE path = ?", parent, root.int("id"), folderPath)
                    parent = try db.query("SELECT id FROM video_groups WHERE path = ?", folderPath).first!.int("id")!
                }
            }
        }
        // Library-root loose files remain their original separate group. Never absorb sibling
        // top-level courses into it: existing channel and collection membership must not expand.
        let scope = rootIDs.map { "WHERE root_id IN (" + $0.sorted().map(String.init).joined(separator: ",") + ") OR " + filter } ?? ""
        try db.execute("""
            UPDATE video_groups SET missing = NOT EXISTS (
              SELECT 1 FROM video_group_members m JOIN items i ON i.id = m.item_id
              WHERE m.group_id = video_groups.id AND i.missing = 0) \(scope);
            """)
    }
}
