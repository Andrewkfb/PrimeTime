"""Port of `Sync/VideoHierarchy.swift`.

Retains the original top-level membership/order for existing courses and creates path identities for deeper
folders. Run inside the sync/migration transaction, never against provider metadata.
"""
from __future__ import annotations

from primetime.database.sqlite import Database


class VideoHierarchy:
    @staticmethod
    def rebuild(db: Database, roots: set[int] | None = None) -> None:
        root_ids = roots
        if root_ids is not None and not root_ids:
            return
        if root_ids is not None:
            filter_sql = "id IN (" + ",".join(str(i) for i in sorted(root_ids)) + ")"
        else:
            filter_sql = "id IN (SELECT DISTINCT video_group_id FROM items)"
        for root in db.query(f"SELECT * FROM video_groups WHERE {filter_sql}"):
            path = root.string("path")
            library = root.int("library_id")
            if path is None or library is None:
                continue
            root_id = root.int("id")
            for video in db.query("SELECT path FROM items WHERE video_group_id = ? AND missing = 0", root_id):
                file = video.string("path")
                if file is None or not file.startswith(path + "/"):
                    continue
                folders = [part for part in file[len(path) + 1:].split("/") if part][:-1]
                parent, folder_path = root_id, path
                for folder in folders:
                    folder_path += "/" + folder
                    db.run("INSERT OR IGNORE INTO video_groups (library_id, name, path, parent_id, root_id) "
                           "VALUES (?, ?, ?, ?, ?)", library, folder, folder_path, parent, root_id)
                    db.run("UPDATE video_groups SET parent_id = ?, root_id = ?, missing = 0 WHERE path = ?",
                           parent, root_id, folder_path)
                    parent = db.query("SELECT id FROM video_groups WHERE path = ?", folder_path)[0].int("id")
        # Library-root loose files remain their original separate group. Never absorb sibling top-level courses
        # into it: existing channel and collection membership must not expand.
        scope = ""
        if root_ids is not None:
            scope = "WHERE root_id IN (" + ",".join(str(i) for i in sorted(root_ids)) + ") OR " + filter_sql
        db.execute(f"""
            UPDATE video_groups SET missing = NOT EXISTS (
              SELECT 1 FROM video_group_members m JOIN items i ON i.id = m.item_id
              WHERE m.group_id = video_groups.id AND i.missing = 0) {scope};
            """)
