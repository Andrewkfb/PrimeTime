"""Port of `Library/LibrarySQL.swift`: shared query fragments. Table aliases are fixed by the callers, never request
input."""
from __future__ import annotations


class LibrarySQL:
    @staticmethod
    def schedulable(table_alias: str = "") -> str:
        field = table_alias + "." if table_alias else ""
        return (f"{field}kind IN ('movie', 'episode', 'video') AND {field}missing = 0\n"
                f"AND {field}problems IN ('', 'faststart') AND COALESCE({field}runtime_ticks, 0) >= 10000000")

    first_video = ("(SELECT f.id FROM items f WHERE f.id IN (SELECT item_id FROM video_group_members WHERE group_id = "
                   "g.id) AND f.missing = 0 ORDER BY f.group_order LIMIT 1) AS first_video")
    series_counts = """(SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.missing = 0) AS episode_count,
      (SELECT SUM(e.runtime_ticks) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.missing = 0) AS series_runtime,
      (SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.problems NOT IN ('', 'faststart')) AS flagged_episodes,
      (SELECT COUNT(*) FROM items e WHERE e.series_id = items.id AND e.kind = 'episode' AND e.problems = 'faststart') AS slow_episodes"""
