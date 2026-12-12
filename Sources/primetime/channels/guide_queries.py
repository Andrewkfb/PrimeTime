"""Port of `Channels/GuideQueries.swift`: airings for the guide, now/next and previews, including the bounded merged
guide that collapses guide blocks and hidden filler."""
from __future__ import annotations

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
            rows = self.db.query_values(f"""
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
                """, from_, from_, to, to, *channel_ids)
            # PERFORMANCE: Swift ends this statement with `ORDER BY a.channel_id, a.start`; SQLite's sort of these wide
            # rows (overviews included) was a third of the query. Sorting the tuples here is several times cheaper.
            # Rows come out of `selected` in airing ID order and SQLite's sorter keeps that order for equal keys, so
            # the airing ID breaks ties the same way (both columns are NOT NULL integers).
            rows.sort(key=_channel_start_id)
        else:
            rows = self.db.query_values(f"{self._SELECT} WHERE a.channel_id IN ({placeholders}) AND a.end > ? AND a.start < ? "
                                 "ORDER BY a.channel_id, a.start", *channel_ids, from_, to)
        result: dict[int, list[Airing]] = {}
        dates: dict[object, datetime] = {}
        make = _airing_from_values
        for values in rows:
            channel = _integer(values[1])
            airings = result.get(channel)  # type: ignore[arg-type]
            if airings is None:
                airings = result[channel] = []  # type: ignore[index]
            airings.append(make(values, dates))
        if not merged:
            return result
        # Whole seconds on both sides, so comparing dates is comparing `timeIntervalSince1970`s.
        low, high = date_from_seconds(from_), date_from_seconds(to)
        return {channel: [airing for airing in GuideQueries.merge_guide(airings)
                          if airing.end > low and airing.start < high]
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
                visible = _replacing(visible, start=start, end=end)
                if visible.guideTitle is not None:
                    visible.title = visible.guideTitle
                    visible.subtitle = None
                result.append(visible)
            elif result and result[-1].end == start:
                result[-1] = _replacing(result[-1], end=end)
            else:
                result.append(_replacing(group[0], end=end, title="Programming", subtitle=None, itemID=0,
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


def _channel_start_id(values: tuple) -> tuple:
    return values[1], values[2], values[0]


def _replacing(airing: Airing, **changes: object) -> Airing:
    """`dataclasses.replace` for `Airing` (no `__post_init__`, no init-only fields) without re-running `__init__`."""
    copy = object.__new__(Airing)
    copy.__dict__.update(airing.__dict__)
    copy.__dict__.update(changes)
    return copy


# `Row` accessor rules for raw column values (`Database.query_values`): BLOBs and other storage classes are None.

def _integer(value: object) -> int | None:
    kind = type(value)
    if kind is int:
        return value  # type: ignore[return-value]
    if kind is float:
        return int(value)  # type: ignore[call-overload]
    return None


def _real(value: object) -> float | None:
    kind = type(value)
    if kind is float:
        return value  # type: ignore[return-value]
    if kind is int:
        return float(value)  # type: ignore[arg-type]
    return None


def _flag(value: object) -> bool:
    """`row.bool(column) or False`."""
    number = _integer(value)
    return number is not None and number != 0


def _airing_from_values(values: tuple, dates: dict[object, datetime]) -> Airing:
    """`GuideQueries.airing` for a `_SELECT` row as a tuple; `dates` caches start/end dates by stored value."""
    (airing_id, channel_id, start, end, item_id, kind, title, year, rating, overview, season, episode, series_title,
     group_name, airing_kind, in_point, out_point, guide_group, guide_title, guide_hidden, loop) = values
    if type(kind) is not str or not kind:
        kind = "movie"
    if type(title) is not str:
        title = "Off Air"
    if type(series_title) is not str:
        series_title = None
    if type(season) is not int:
        season = _integer(season)
    if type(episode) is not int:
        episode = _integer(episode)
    subtitle: str | None = None
    if kind == "episode":
        code = " ".join(part for part in (f"S{season}" if season is not None else None,
                                          f"E{episode}" if episode is not None else None) if part is not None)
        subtitle = f"{code} · {title}" if code else title
        if series_title is not None:
            title = series_title
    elif kind == "video":
        subtitle = group_name if type(group_name) is str else None
    if type(item_id) is not int:
        item_id = _integer(item_id)
    start_date = dates.get(start)
    if start_date is None:
        start_date = dates[start] = date_from_seconds(_integer(start))  # type: ignore[arg-type]
    end_date = dates.get(end)
    if end_date is None:
        end_date = dates[end] = date_from_seconds(_integer(end))  # type: ignore[arg-type]
    in_point = _real(in_point)
    # Airing(...) without the keyword-argument __init__; keys in field order, as __init__ would set them.
    airing = object.__new__(Airing)
    airing.__dict__ = {
        "id": _integer(airing_id), "channelID": _integer(channel_id), "start": start_date, "end": end_date,
        "itemID": item_id if item_id is not None else 0, "kind": kind, "title": title, "subtitle": subtitle,
        "seriesTitle": series_title, "seasonNumber": season, "episodeNumber": episode, "year": _integer(year),
        "officialRating": rating if type(rating) is str else None,
        "overview": overview if type(overview) is str else None,
        "imageURL": f"/api/images/items/{item_id}" if item_id is not None else None,
        "airingKind": airing_kind if type(airing_kind) is str and airing_kind else "program",
        "inPoint": in_point if in_point is not None else 0.0, "outPoint": _real(out_point), "loop": _flag(loop),
        "guideGroup": guide_group if type(guide_group) is str else None,
        "guideTitle": guide_title if type(guide_title) is str else None, "guideHidden": _flag(guide_hidden)}
    return airing
