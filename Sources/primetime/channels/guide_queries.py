"""Port of `Channels/GuideQueries.swift`: airings for the guide, now/next and previews, including the bounded merged
guide that collapses guide blocks and hidden filler."""
from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import TYPE_CHECKING

from primetime.core.channels import Airing, ChannelSummary, NowResponse, date_from_seconds
from primetime.database.sqlite import Row

if TYPE_CHECKING:
    from primetime.database.sqlite import Database
    from primetime.programming.playout_builder import AiringDraft


class GuideQueries:
    _SELECT = """
        SELECT a.id AS airing_id, a.channel_id, a.start, a.end, a.item_id, i.kind, i.title, i.year,
          i.official_rating, i.overview, i.season_number, i.episode_number, s.title AS series_title, g.name AS group_name,
          a.airing_kind, a.in_point, a.out_point, a.guide_group, a.guide_title, a.guide_hidden, a.loop
        FROM airings a LEFT JOIN items i ON i.id = a.item_id
        LEFT JOIN items s ON s.id = i.series_id
        LEFT JOIN video_groups g ON g.id = i.video_group_id
        """

    def __init__(self, db: Database):
        self.db = db

    def airing(self, row: Row) -> Airing:
        kind = row.string("kind") or "movie"
        title = row.string("title")
        title = "Off Air" if title is None else title
        subtitle: str | None = None
        season, episode = row.int("season_number"), row.int("episode_number")
        if kind == "episode":
            code = " ".join(part for part in (f"S{season}" if season is not None else None,
                                              f"E{episode}" if episode is not None else None) if part is not None)
            subtitle = " · ".join(part for part in (code if code else None, title) if part is not None)
            series_title = row.string("series_title")
            title = series_title if series_title is not None else title
        elif kind == "video":
            subtitle = row.string("group_name")
        item_id = row.int("item_id")
        in_point = row.double("in_point")
        return Airing(
            id=row.int("airing_id"), channelID=row.int("channel_id"),  # type: ignore[arg-type]
            start=date_from_seconds(row.int("start")),  # type: ignore[arg-type]
            end=date_from_seconds(row.int("end")),  # type: ignore[arg-type]
            itemID=item_id if item_id is not None else 0, kind=kind, title=title, subtitle=subtitle,
            seriesTitle=row.string("series_title"), seasonNumber=season, episodeNumber=episode, year=row.int("year"),
            officialRating=row.string("official_rating"), overview=row.string("overview"),
            imageURL=f"/api/images/items/{item_id}" if item_id is not None else None,
            airingKind=row.string("airing_kind") or "program", inPoint=in_point if in_point is not None else 0.0,
            outPoint=row.double("out_point"), loop=row.bool("loop") or False, guideGroup=row.string("guide_group"),
            guideTitle=row.string("guide_title"), guideHidden=row.bool("guide_hidden") or False)

    def airings(self, channel_ids: list[int], from_: int, to: int, merged: bool = False) -> dict[int, list[Airing]]:
        """Airings overlapping `from_..<to` for the channels, keyed by channel ID (Swift `airings(channelIDs:from:
        to:merged:)`)."""
        if not channel_ids:
            return {}
        placeholders = ",".join("?" for _ in channel_ids)
        if merged:
            # Include the preceding visible program and following hidden rows, even when the
            # requested window lies entirely inside filler. Expand each overlapping group once
            # through the channel/group index instead of testing every airing against the window.
            rows = self.db.query(f"""
                WITH windows AS (
                  SELECT c.id,
                    COALESCE((SELECT start FROM airings WHERE channel_id = c.id AND guide_hidden = 0 AND start <= ? ORDER BY start DESC LIMIT 1), ?) AS lo,
                    COALESCE((SELECT start FROM airings WHERE channel_id = c.id AND guide_hidden = 0 AND start >= ? ORDER BY start LIMIT 1), ?) AS hi
                  FROM channels c WHERE c.id IN ({placeholders})
                ), context AS MATERIALIZED (
                  SELECT a.id, a.channel_id, a.guide_group FROM airings a JOIN windows w ON w.id = a.channel_id
                  WHERE a.end > w.lo AND a.start < w.hi
                ), guide_groups AS (
                  SELECT DISTINCT channel_id, guide_group FROM context WHERE guide_group IS NOT NULL
                ), selected AS (
                  SELECT id FROM context
                  UNION
                  SELECT a.id FROM guide_groups g JOIN airings a ON a.channel_id = g.channel_id AND a.guide_group = g.guide_group
                )
                {self._SELECT} WHERE a.id IN (SELECT id FROM selected)
                ORDER BY a.channel_id, a.start
                """, from_, from_, to, to, *channel_ids)
        else:
            rows = self.db.query(f"{self._SELECT} WHERE a.channel_id IN ({placeholders}) AND a.end > ? AND a.start < ? "
                                 "ORDER BY a.channel_id, a.start", *channel_ids, from_, to)
        result: dict[int, list[Airing]] = {}
        for row in rows:
            result.setdefault(row.int("channel_id"), []).append(self.airing(row))  # type: ignore[arg-type]
        if not merged:
            return result
        return {channel: [airing for airing in GuideQueries.merge_guide(airings)
                          if airing.end.timestamp() > float(from_) and airing.start.timestamp() < float(to)]
                for channel, airings in result.items()}

    @staticmethod
    def merge_guide(airings: list[Airing]) -> list[Airing]:
        groups: list[list[Airing]] = []
        for airing in airings:
            key = airing.guideGroup
            if key is not None and groups and groups[-1][-1].guideGroup == key:
                groups[-1].append(airing)
            else:
                groups.append([airing])
        result: list[Airing] = []
        for group in groups:
            start, end = group[0].start, group[-1].end
            visible = next((airing for airing in group if airing.guideHidden is not True), None)
            if visible is not None:
                visible = dataclasses.replace(visible, start=start, end=end)
                if visible.guideTitle is not None:
                    visible.title = visible.guideTitle
                    visible.subtitle = None
                result.append(visible)
            elif result and result[-1].end == start:
                result[-1] = dataclasses.replace(result[-1], end=end)
            else:
                result.append(dataclasses.replace(group[0], end=end, title="Programming", subtitle=None, itemID=0,
                                                  imageURL=None))
        return result

    def upcoming(self, channel_id: int, after: int, count: int) -> list[Airing]:
        """Swift `upcoming(channelID:after:count:)`."""
        return [self.airing(row) for row in self.db.query(
            f"{self._SELECT} WHERE a.channel_id = ? AND a.end > ? ORDER BY a.start LIMIT ?", channel_id, after, count)]

    def now(self, channel: ChannelSummary, at: float | datetime) -> NowResponse:
        """Swift `now(channel:at:)`."""
        moment = at.timestamp() if isinstance(at, datetime) else float(at)
        upcoming = self.upcoming(channel.id, int(moment), 2)
        current = upcoming[0] if upcoming and upcoming[0].start.timestamp() <= moment else None
        following = (upcoming[0] if upcoming else None) if current is None else (upcoming[1] if len(upcoming) > 1
                                                                                  else None)
        return NowResponse(channel=channel, current=current, next=following)

    def preview_airings(self, drafts: list[AiringDraft], channel_id: int) -> list[Airing]:
        """Item details for preview airings that aren't stored yet."""
        result = []
        for index, draft in enumerate(drafts):
            rows = self.db.query("""
                SELECT i.id AS item_id, i.kind, i.title, i.year, i.official_rating, i.overview, i.season_number,
                  i.episode_number, s.title AS series_title, g.name AS group_name
                FROM items i LEFT JOIN items s ON s.id = i.series_id LEFT JOIN video_groups g ON g.id = i.video_group_id
                WHERE i.id = ?
                """, draft.item_id)
            row = rows[0] if rows else self.db.query("SELECT NULL AS item_id")[0]
            result.append(self.airing(row.merging({
                "airing_id": -index - 1, "channel_id": channel_id, "start": draft.start, "end": draft.end,
                "airing_kind": draft.airing_kind, "in_point": float(draft.in_point), "out_point": draft.out_point,
                "guide_group": draft.guide_group, "guide_title": draft.guide_title,
                "guide_hidden": int(draft.guide_hidden), "loop": int(draft.loop)})))
        return result
