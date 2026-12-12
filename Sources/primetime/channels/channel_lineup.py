"""Port of `Channels/ChannelLineup.swift`: the channel list with each channel's current title, missing entries and
schedule horizon, and the next free channel number."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from primetime.channels.channel_store import ChannelStore, ChannelValidationError
from primetime.core.channels import ChannelGroupInfo, ChannelSummary

if TYPE_CHECKING:
    from primetime.database.sqlite import Database, Row


@dataclass
class LineupRow:
    """Swift `ChannelLineup.Row`."""

    channel: ChannelSummary
    currentTitle: str | None
    hasScheduledMedia: bool
    missingEntries: int
    horizonSeconds: int


@dataclass
class ChannelLineup:
    Row = LineupRow

    channels: list[LineupRow]
    groups: list[ChannelGroupInfo]


@dataclass
class NextChannelNumber:
    number: int | None = None


def add_channel_lineup_routes(api: Any, services: Any) -> None:
    """Swift `addChannelLineupRoutes(_:services:)`."""
    db = services.db
    store = ChannelStore(db)

    def next_number(_request: Any) -> NextChannelNumber:
        try:
            return NextChannelNumber(number=store.next_free_number())
        except ChannelValidationError:
            return NextChannelNumber(number=None)

    def lineup(_request: Any) -> ChannelLineup:
        now = int(time.time())
        return db.with_lock(lambda: read_lineup(db, store, now))

    api.get("channels/next-number", next_number)
    api.get("channels/lineup", lineup)


def read_lineup(db: Database, store: ChannelStore, now: int) -> ChannelLineup:
    channels = store.summaries()
    missing = db.query("""
        SELECT e.channel_id, COUNT(*) AS count FROM channel_entries e
        LEFT JOIN items i ON e.kind IN ('movie', 'series', 'episode', 'video') AND i.id = e.ref_id AND i.kind = e.kind
        LEFT JOIN video_groups v ON e.kind = 'videoGroup' AND v.id = e.ref_id
        LEFT JOIN provider_collections j ON e.kind = 'collection' AND j.id = e.ref_id
        LEFT JOIN collections p ON e.kind = 'pcollection' AND p.id = e.ref_id
        WHERE CASE e.kind
            WHEN 'videoGroup' THEN COALESCE(v.missing, 1)
            WHEN 'collection' THEN COALESCE(j.missing, 1)
            WHEN 'pcollection' THEN p.id IS NULL
            WHEN 'rule' THEN 0
            ELSE COALESCE(i.missing, 1)
        END
        GROUP BY e.channel_id
        """)
    missing_counts: dict[int, int] = {}
    for row in missing:
        channel_id = row.int("channel_id")
        if channel_id is not None:
            count = row.int("count")
            missing_counts[channel_id] = count if count is not None else 0

    # Index-backed current and final airing lookups per channel. Only one row per channel is returned.
    schedule = db.query("""
        SELECT c.id, a.airing_kind, i.title, s.title AS series_title,
            (SELECT tail.end FROM airings tail
             WHERE tail.channel_id = c.id ORDER BY tail.start DESC LIMIT 1) AS horizon,
            (a.item_id IS NOT NULL OR EXISTS (
                SELECT 1 FROM airings ahead
                WHERE ahead.channel_id = c.id AND ahead.start > ? AND ahead.item_id IS NOT NULL
            )) AS has_media
        FROM channels c
        LEFT JOIN airings a ON a.id = (
            SELECT cur.id FROM airings cur WHERE cur.channel_id = c.id AND cur.start <= ?
            ORDER BY cur.start DESC LIMIT 1
        ) AND a.end > ?
        LEFT JOIN items i ON i.id = a.item_id
        LEFT JOIN items s ON s.id = i.series_id
        """, now, now, now)
    schedules = {row.int("id"): row for row in schedule if row.int("id") is not None}
    rows = []
    for channel in channels:
        row = schedules.get(channel.id)
        has_media = row.bool("has_media") if row is not None else None
        horizon = row.int("horizon") if row is not None else None
        rows.append(LineupRow(channel=channel, currentTitle=current_lineup_title(row),
                              hasScheduledMedia=has_media if has_media is not None else False,
                              missingEntries=missing_counts.get(channel.id, 0),
                              horizonSeconds=max(0, (horizon if horizon is not None else now) - now)))
    return ChannelLineup(channels=rows, groups=store.groups())


def current_lineup_title(row: Row | None) -> str | None:
    kind = row.string("airing_kind") if row is not None else None
    if kind is None:
        return None
    if kind == "offAir":
        return "Off air"
    title = row.string("title") if row is not None else None
    if title is None:
        return "Media unavailable"
    if kind == "filler":
        return f"Filler · {title}"
    if kind == "fallback":
        return f"Fallback · {title}"
    series = row.string("series_title") if row is not None else None
    return title if series is None else f"{series} · {title}"
