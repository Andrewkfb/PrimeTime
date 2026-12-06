/// Shared query fragments. Table aliases are fixed by the callers, never request input.
enum LibrarySQL {
    static func schedulable(_ tableAlias: String = "") -> String {
        let field = tableAlias.isEmpty ? "" : tableAlias + "."
        return """
            \(field)kind IN ('movie', 'episode', 'video') AND \(field)missing = 0
            AND \(field)problems IN ('', 'faststart') AND COALESCE(\(field)runtime_ticks, 0) >= 10000000
            """
    }

    static let firstVideo = """
        (SELECT f.id FROM items f WHERE f.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND f.missing = 0 ORDER BY f.group_order LIMIT 1) AS first_video
        """
    static let seriesCounts = """
        (SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.missing = 0) AS episode_count,
              (SELECT SUM(e.runtime_ticks) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.missing = 0) AS series_runtime,
              (SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.problems NOT IN ('', 'faststart')) AS flagged_episodes,
              (SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.problems = 'faststart') AS slow_episodes
        """
}
