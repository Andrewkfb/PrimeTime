"""Port of `Library/LibraryQueries.swift`: the read side of the library cache for the admin API."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.database.sqlite import Database, Row
from primetime.library.library_sql import LibrarySQL
from primetime.providers.library_provider import ProviderPerson, ProviderStream
from primetime.sync.eligibility import Eligibility, MediaProblem
from primetime.sync.library_sync import SyncStatus
from primetime.sync.personal_data_cache import PersonalDataCache
from primetime.sync.video_groups import deleting_last_path_component, natural_key

if TYPE_CHECKING:
    from primetime.providers.library_provider import LibraryProvider


@dataclass
class LibraryCounts:
    movies: int = 0
    series: int = 0
    episodes: int = 0
    videos: int = 0
    playable: int = 0
    videoGroups: int = 0
    collections: int = 0
    flagged: int = 0
    slow: int = 0
    missing: int = 0


@dataclass
class CachedLibrary:
    id: int
    providerID: str
    name: str
    kind: str | None
    locations: list[str]


@dataclass
class LibraryOverview:
    configured: bool
    webhookEnabled: bool
    sync: SyncStatus
    counts: LibraryCounts
    libraries: list[CachedLibrary]
    genres: list[str]


@dataclass(kw_only=True)
class LibraryEntry:
    """One card or table row in the library browser."""

    id: int
    #: movie, series, episode, video or videoGroup
    kind: str
    title: str
    subtitle: str | None = None
    year: int | None = None
    runtimeTicks: int | None = None
    officialRating: str | None = None
    communityRating: float | None = None
    genres: list[str]
    container: str | None = None
    video: str | None = None
    audio: str | None = None
    dateAdded: str | None = None
    #: ok, unchecked, slow, flagged or missing
    status: str
    problems: list[str]
    imageURL: str | None = None
    count: int | None = None
    # Flagged tab only.
    path: str | None = None
    problemSummaries: list[str] | None = None
    advice: str | None = None
    fixCommand: str | None = None
    usedBy: list[str] | None = None


@dataclass
class LibraryPage:
    total: int
    offset: int
    entries: list[LibraryEntry]


@dataclass
class ProblemInfo:
    code: str
    summary: str


@dataclass
class EpisodeGroup:
    season: int | None
    title: str
    episodes: list[LibraryEntry]


@dataclass(kw_only=True)
class ItemDetail:
    entry: LibraryEntry
    overview: str | None = None
    path: str | None = None
    providerID: str
    providerURL: str | None = None
    libraryName: str | None = None
    premiereDate: str | None = None
    criticRating: float | None = None
    seasonNumber: int | None = None
    episodeNumber: int | None = None
    seriesID: int | None = None
    seriesTitle: str | None = None
    videoGroupID: int | None = None
    videoGroupName: str | None = None
    relativePath: str | None = None
    fileSize: int | None = None
    faststart: bool | None = None
    people: list[ProviderPerson]
    tags: list[str]
    streams: list[ProviderStream]
    problems: list[ProblemInfo]
    advice: str | None = None
    fixCommand: str | None = None
    played: bool
    favorite: bool
    personalDataAvailable: bool
    #: Channels that use this item (M2).
    usedBy: list[str]
    seasons: list[EpisodeGroup] | None = None
    possibleSeriesFolderMismatch: bool | None = None


@dataclass(kw_only=True)
class VideoGroupDetail:
    entry: LibraryEntry
    path: str
    libraryName: str
    #: Merged subfolders, relative to the group folder.
    subfolders: list[str]
    folders: list[LibraryEntry] = field(default_factory=list)
    parentID: int | None = None
    videos: list[LibraryEntry]
    usedBy: list[str]


class LibraryTab(StrEnum):
    movies = "movies"
    shows = "shows"
    videos = "videos"
    flagged = "flagged"


_VIDEO_NAMES = {"h264": "H.264", "hevc": "HEVC", "av1": "AV1", "vp9": "VP9", "mpeg4": "MPEG-4", "mpeg2video": "MPEG-2"}
_AUDIO_NAMES = {"aac": "AAC", "ac3": "AC3", "eac3": "EAC3", "dts": "DTS", "truehd": "TrueHD", "flac": "FLAC",
                "mp3": "MP3", "opus": "Opus"}


def _first_int(rows: list[Row], column: str = "n") -> int:
    return (rows[0].int(column) if rows else None) or 0


class LibraryQueries:
    """Swift `LibraryQueries`."""

    sorts = {
        "title": "sort_title ASC", "added": "date_added DESC", "year": "year DESC, sort_title ASC",
        "runtime": "runtime_ticks DESC", "rating": "community_rating DESC, sort_title ASC",
    }

    def __init__(self, db: Database):
        self.db = db

    def counts(self) -> LibraryCounts:
        counts = LibraryCounts()
        for row in self.db.query(f"""
            SELECT kind, COUNT(*) AS n,
                   SUM({LibrarySQL.schedulable()}) AS playable
            FROM items WHERE missing = 0 GROUP BY kind
            """):
            n = row.int("n") or 0
            counts.playable += row.int("playable") or 0
            kind = row.string("kind")
            if kind == "movie":
                counts.movies = n
            elif kind == "series":
                counts.series = n
            elif kind == "episode":
                counts.episodes = n
            elif kind == "video":
                counts.videos = n
        counts.videoGroups = _first_int(self.db.query("SELECT COUNT(*) AS n FROM video_groups WHERE missing = 0"))
        counts.collections = _first_int(self.db.query(
            "SELECT COUNT(*) AS n FROM provider_collections WHERE missing = 0"))
        for item in self.db.query("SELECT problems, missing FROM items WHERE problems <> ''"):
            problems = self.problems(item.string("problems"))
            if item.bool("missing") is True:
                counts.missing += 1
            if any(problem.blocks_playback for problem in problems):
                counts.flagged += 1
            elif MediaProblem.faststart in problems:
                counts.slow += 1
        return counts

    def libraries(self) -> list[CachedLibrary]:
        return [CachedLibrary(id=row.int("id"), providerID=row.string("provider_id"), name=row.string("name"),
                              kind=row.string("kind"), locations=self.decode(list[str], row.string("locations")) or [])
                for row in self.db.query("SELECT id, provider_id, name, kind, locations FROM libraries "
                                         "WHERE missing = 0 ORDER BY name")]

    def genres(self) -> list[str]:
        return [genre for row in self.db.query("""
            SELECT DISTINCT value AS genre FROM items, json_each(items.genres)
            WHERE missing = 0 AND kind IN ('movie', 'series', 'video') ORDER BY value COLLATE NOCASE
            """) if (genre := row.string("genre")) is not None]

    # MARK: Lists

    def page(self, tab: LibraryTab, search: str | None, genre: str | None, sort: str | None, offset: int,
             limit: int) -> LibraryPage:
        if tab is LibraryTab.videos:
            return self._video_groups(search, offset, limit)
        conditions: list[str] = []
        values: list[Any] = []
        if tab is LibraryTab.movies:
            conditions.append("kind = 'movie' AND missing = 0")
        elif tab is LibraryTab.shows:
            conditions.append("kind = 'series' AND missing = 0")
        elif tab is LibraryTab.flagged:
            conditions.append("kind IN ('movie', 'episode', 'video') AND problems <> ''")
        if search:
            conditions.append("title LIKE ? ESCAPE '\\'")
            values.append("%" + self.like_escaped(search) + "%")
        if genre:
            conditions.append("EXISTS (SELECT 1 FROM json_each(items.genres) WHERE value = ?)")
            values.append(genre)
        where = " AND ".join(conditions)
        order = "missing DESC, sort_title ASC" if tab is LibraryTab.flagged else \
            self.sorts.get(sort if sort is not None else "title", self.sorts["title"])
        total = _first_int(self.db.query(f"SELECT COUNT(*) AS n FROM items WHERE {where}", *values))
        rows = self.db.query(f"""
            SELECT items.*,
              {LibrarySQL.series_counts},
              (SELECT title FROM items s WHERE s.id = items.series_id) AS series_title
            FROM items WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?
            """, *values, limit, offset)
        entries = []
        for row in rows:
            entry = self.entry(row)
            if tab is LibraryTab.flagged:
                self._add_fix(entry, row)
            entries.append(entry)
        return LibraryPage(total=total, offset=offset, entries=entries)

    def _add_fix(self, entry: LibraryEntry, row: Row) -> None:
        problems = self.problems(row.string("problems"))
        streams = self.decode(list[ProviderStream], row.string("streams")) or []
        entry.path = row.string("path")
        entry.problemSummaries = [problem.summary for problem in problems]
        entry.advice = Eligibility.advice(problems)
        entry.fixCommand = Eligibility.fix_command(entry.path, problems, streams) if entry.path is not None else None
        # Channels using it directly, through its show or through its video group.
        try:
            used = self.db.query("""
                SELECT DISTINCT c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
                WHERE (e.kind = ? AND e.ref_id = ?) OR (e.kind = 'series' AND e.ref_id = ?) OR (e.kind = 'videoGroup' AND e.ref_id IN (SELECT group_id FROM video_group_members WHERE item_id = ?))
                ORDER BY c.number
                """, row.string("kind"), row.int("id"), row.int("series_id"), row.int("id"))
            entry.usedBy = [f"{channel.int('number')} {channel.string('name')}" for channel in used]
        except Exception:  # noqa: BLE001 - Swift `try?`
            entry.usedBy = []

    def _video_groups(self, search: str | None, offset: int, limit: int) -> LibraryPage:
        condition = "g.missing = 0"
        values: list[Any] = []
        if search:
            condition += (" AND (g.name LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM items v WHERE v.id IN (SELECT "
                          "item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0 AND v.title LIKE ? "
                          "ESCAPE '\\'))")
            pattern = "%" + self.like_escaped(search) + "%"
            values += [pattern, pattern]
        total = _first_int(self.db.query(f"SELECT COUNT(*) AS n FROM video_groups g WHERE {condition}", *values))
        # PERFORMANCE: Swift joins `items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id)`,
        # which re-runs the view for every group and item pair (about 14 s on the NAS library). Joining the view's rows
        # first gives the same groups, aggregates and order: an item belongs to a group at most once, and the extra
        # NULL rows for missing items are ignored by COUNT/SUM/MAX and add 0 to the CASE sums.
        rows = self.db.query(f"""
            SELECT g.id, g.name, l.name AS library_name,
              COUNT(v.id) AS videos, SUM(v.runtime_ticks) AS runtime, MAX(v.date_added) AS added,
              SUM(CASE WHEN v.problems NOT IN ('', 'faststart') THEN 1 ELSE 0 END) AS flagged,
              SUM(CASE WHEN v.problems = 'faststart' THEN 1 ELSE 0 END) AS slow,
              {LibrarySQL.first_video}
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            LEFT JOIN video_group_members m ON m.group_id = g.id LEFT JOIN items v ON v.id = m.item_id AND v.missing = 0
            WHERE {condition} GROUP BY g.id ORDER BY g.name COLLATE NOCASE LIMIT ? OFFSET ?
            """, *values, limit, offset)
        return LibraryPage(total=total, offset=offset, entries=[self._group_entry(row) for row in rows])

    def _group_entry(self, row: Row) -> LibraryEntry:
        videos = row.int("videos") or 0
        flagged = row.int("flagged") or 0
        first_video = row.int("first_video")
        return LibraryEntry(
            id=row.int("id"), kind="videoGroup", title=row.string("name") or "", subtitle=row.string("library_name"),
            runtimeTicks=row.int("runtime"), genres=[], dateAdded=row.string("added"),
            status="flagged" if flagged > 0 else ("slow" if (row.int("slow") or 0) > 0 else "ok"), problems=[],
            imageURL=f"/api/images/items/{first_video}" if first_video is not None else None, count=videos)

    def entry(self, row: Row) -> LibraryEntry:
        kind = row.string("kind") or "movie"
        problems = self.problems(row.string("problems"))
        subtitle: str | None = None
        runtime = row.int("runtime_ticks")
        count: int | None = None
        status = self.status(problems, row.bool("faststart"), kind, row.string("path"))
        if kind == "series":
            count = row.int("episode_count")
            runtime = row.int("series_runtime")
            subtitle = None if count is None else ("1 episode" if count == 1 else f"{count} episodes")
            if (row.int("flagged_episodes") or 0) > 0:
                status = "flagged"
            elif (row.int("slow_episodes") or 0) > 0:
                status = "slow"
        elif kind == "episode":
            season, episode = row.int("season_number"), row.int("episode_number")
            code = (f"S{season}" if season is not None else "") + (f"E{episode}" if episode is not None else "")
            subtitle = " · ".join(part for part in (row.string("series_title"), code or None) if part is not None)
        elif kind == "video":
            subtitle = row.string("relative_path")
        has_image = row.string("image_tag") is not None
        item_id = row.int("id")
        return LibraryEntry(
            id=item_id, kind=kind, title=row.string("title") or "", subtitle=subtitle, year=row.int("year"),
            runtimeTicks=runtime, officialRating=row.string("official_rating"),
            communityRating=row.double("community_rating"),
            genres=self.decode(list[str], row.string("genres")) or [], container=row.string("container"),
            video=self.video_label(row.string("video_codec"), row.int("height")),
            audio=self.audio_label(row.string("audio_codec"), row.int("audio_channels")),
            dateAdded=row.string("date_added"), status=status, problems=[problem.value for problem in problems],
            imageURL=f"/api/images/items/{item_id}" if has_image or kind == "episode" else None, count=count)

    # MARK: Details

    def item(self, id: int, provider: LibraryProvider | None) -> ItemDetail | None:  # noqa: A002 - Swift name
        rows = self.db.query(f"""
            SELECT items.*, l.name AS library_name, s.title AS series_title, g.name AS group_name,
              {LibrarySQL.series_counts}
            FROM items
            LEFT JOIN libraries l ON l.id = items.library_id
            LEFT JOIN items s ON s.id = items.series_id
            LEFT JOIN video_groups g ON g.id = items.video_group_id
            WHERE items.id = ? AND items.kind <> 'season'
            """, id)
        if not rows:
            return None
        row = rows[0]
        problems = self.problems(row.string("problems"))
        streams = self.decode(list[ProviderStream], row.string("streams")) or []
        provider_id = row.string("provider_id")
        path = row.string("path")
        seasons: list[EpisodeGroup] | None = None
        mismatch: bool | None = None
        if row.string("kind") == "series":
            episodes = self.db.query("""
                SELECT items.*, NULL AS series_title FROM items
                WHERE series_id = ? AND kind = 'episode'
                ORDER BY missing, COALESCE(season_number, 9999), COALESCE(episode_number, 9999), sort_title
                """, id)
            groups: list[EpisodeGroup] = []
            for episode in episodes:
                season = episode.int("season_number")
                if not groups or groups[-1].season != season:
                    title = "Episodes" if season is None else ("Specials" if season == 0 else f"Season {season}")
                    groups.append(EpisodeGroup(season=season, title=title, episodes=[]))
                groups[-1].episodes.append(self.entry(episode))
            seasons = groups
            if path is not None and self._has_separate_season_trees(path, episodes):
                mismatch = True
        return ItemDetail(
            entry=self.entry(row), overview=row.string("overview"), path=path, providerID=provider_id,
            providerURL=provider.web_url(provider_id) if provider is not None else None,
            libraryName=row.string("library_name"), premiereDate=row.string("premiere_date"),
            criticRating=row.double("critic_rating"), seasonNumber=row.int("season_number"),
            episodeNumber=row.int("episode_number"), seriesID=row.int("series_id"),
            seriesTitle=row.string("series_title"), videoGroupID=row.int("video_group_id"),
            videoGroupName=row.string("group_name"), relativePath=row.string("relative_path"),
            fileSize=row.int("file_size"), faststart=row.bool("faststart"),
            people=self.decode(list[ProviderPerson], row.string("people")) or [],
            tags=self.decode(list[str], row.string("tags")) or [], streams=streams,
            problems=[ProblemInfo(code=problem.value, summary=problem.summary) for problem in problems],
            advice=None if not problems else Eligibility.advice(problems),
            fixCommand=Eligibility.fix_command(path, problems, streams) if path is not None else None,
            played=row.bool("played") or False, favorite=row.bool("favorite") or False,
            personalDataAvailable=PersonalDataCache(self.db).state() is PersonalDataCache.State.ready, usedBy=[],
            seasons=seasons, possibleSeriesFolderMismatch=mismatch)

    @staticmethod
    def _has_separate_season_trees(series_path: str, episodes: list[Row]) -> bool:
        """Two distinct subfolders with season directories suggest that a series record is a category."""

        def components(path: str) -> list[str]:
            return [part for part in path.replace("\\", "/").split("/") if part]

        def is_season(component: str) -> bool:
            name = component.lower()
            if name.startswith("season "):
                return _swift_int(name[7:])
            return name.startswith("s") and _swift_int(name[1:])

        root = components(series_path)
        if not root:
            return False
        branches: set[str] = set()
        for episode in episodes:
            if episode.bool("missing") is True:
                continue
            path = episode.string("path")
            if path is None:
                continue
            parts = components(path)
            if parts[:len(root)] != root:
                continue
            folders = parts[len(root):-1]
            if not folders or is_season(folders[0]) or not any(is_season(folder) for folder in folders[1:]):
                continue
            branches.add(folders[0])
            if len(branches) > 1:
                return True
        return False

    def video_group(self, id: int) -> VideoGroupDetail | None:  # noqa: A002 - Swift name
        rows = self.db.query(f"""
            SELECT g.id, g.name, g.path, g.parent_id, l.name AS library_name,
              COUNT(v.id) AS videos, SUM(v.runtime_ticks) AS runtime, MAX(v.date_added) AS added,
              SUM(CASE WHEN v.problems NOT IN ('', 'faststart') THEN 1 ELSE 0 END) AS flagged,
              SUM(CASE WHEN v.problems = 'faststart' THEN 1 ELSE 0 END) AS slow,
              {LibrarySQL.first_video}
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            LEFT JOIN items v ON v.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) AND v.missing = 0
            WHERE g.id = ? GROUP BY g.id
            """, id)
        if not rows or rows[0].int("id") is None:
            return None
        group = rows[0]
        videos = [self.entry(row) for row in self.db.query("""
            SELECT items.*, NULL AS series_title FROM items WHERE id IN (SELECT item_id FROM video_group_members WHERE group_id = ?)
            ORDER BY missing, group_order, relative_path
            """, id)]
        subfolders = sorted({deleting_last_path_component(video.subtitle) for video in videos
                             if video.subtitle is not None and "/" in video.subtitle}, key=natural_key)
        folders = [self._group_entry(row) for row in self.db.query(
            "SELECT id, name FROM video_groups WHERE parent_id = ? AND missing = 0 ORDER BY name", id)]
        return VideoGroupDetail(entry=self._group_entry(group), path=group.string("path") or "",
                                libraryName=group.string("library_name") or "", subfolders=subfolders,
                                folders=folders, parentID=group.int("parent_id"), videos=videos, usedBy=[])

    def image_source(self, item_id: int) -> tuple[str, str | None] | None:
        """`(provider_id, tag)` of the item's image, or its series' image when the item has none."""
        rows = self.db.query("""
            SELECT items.provider_id, items.image_tag, items.kind, s.provider_id AS series_provider_id, s.image_tag AS series_tag
            FROM items LEFT JOIN items s ON s.id = items.series_id WHERE items.id = ?
            """, item_id)
        if not rows:
            return None
        row = rows[0]
        series = row.string("series_provider_id")
        if row.string("image_tag") is None and series is not None:
            return series, row.string("series_tag")
        return row.string("provider_id"), row.string("image_tag")

    # MARK: Helpers

    @staticmethod
    def status(problems: list[MediaProblem], faststart: bool | None, kind: str, path: str | None = None) -> str:
        if MediaProblem.missing in problems:
            return "missing"
        if any(problem.blocks_playback for problem in problems):
            return "flagged"
        if MediaProblem.faststart in problems:
            return "slow"
        if faststart is None and kind in ("movie", "episode", "video") and (path is None or Eligibility.mp4_path(path)):
            return "unchecked"
        return "ok"

    @staticmethod
    def problems(text: str | None) -> list[MediaProblem]:
        return [problem for raw in (text or "").split(",") if raw if (problem := MediaProblem.parse(raw)) is not None]

    @staticmethod
    def decode(cls: Any, text: str | None) -> Any:
        """Swift `decode(_:_:)`: `text` decoded as `cls`, or None."""
        if text is None:
            return None
        try:
            return swiftjson.decode(cls, swiftjson.loads(text.encode("utf-8")))
        except swiftjson.DecodeError:
            return None

    @staticmethod
    def like_escaped(text: str) -> str:
        return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def video_label(codec: str | None, height: int | None) -> str | None:
        if codec is None:
            return None
        name = _VIDEO_NAMES.get(codec.lower(), codec.upper())
        if height is None:
            return name
        resolution = ("4K" if height >= 2000 else "1080p" if height >= 1000 else "720p" if height >= 700
                      else f"{height}p")
        return f"{name} {resolution}"

    @staticmethod
    def audio_label(codec: str | None, channels: int | None) -> str | None:
        if codec is None:
            return None
        name = _AUDIO_NAMES.get(codec.lower(), codec.upper())
        if channels is None:
            return name
        layout = {1: "Mono", 2: "2.0", 6: "5.1", 8: "7.1"}.get(channels, f"{channels}ch")
        return f"{name} {layout}"


def _swift_int(text: str) -> bool:
    """`Int(text) != nil`."""
    from primetime.util import swift_int
    return swift_int(text) is not None
