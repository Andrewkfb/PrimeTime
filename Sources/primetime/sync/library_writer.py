"""Port of `Sync/LibraryWriter.swift`: writes provider data into the SQLite cache.

Call within a transaction; `stamp` marks every row touched by this run so a full sync can tell what disappeared.
Only used from `LibrarySync`'s worker. JSON columns are written with Swift's `.sortedKeys` encoder output, byte for
byte, so either server reads them.
"""
from __future__ import annotations

import marshal
from dataclasses import dataclass
from typing import Any

from primetime import swiftjson
from primetime.configuration import ConfigurationError
from primetime.database.sqlite import Database
from primetime.providers.library_provider import (
    ProviderCollection,
    ProviderItem,
    ProviderItemKind,
    ProviderLibrary,
    ProviderPerson,
    ProviderStream,
    ProviderUserData,
    ProviderUserDataChange,
)
from primetime.sync.eligibility import Eligibility, MediaProblem
from primetime.sync.faststart_probe import FaststartProbe
from primetime.sync.video_groups import (
    VideoGroupPlacement,
    last_path_component,
    video_group_order,
    video_group_placement,
)
from primetime.sync.video_hierarchy import VideoHierarchy


def _like_escaped(text: str) -> str:
    from primetime.library.library_queries import LibraryQueries
    return LibraryQueries.like_escaped(text)


def _sorted_json(value: Any) -> str:
    """Swift's `.sortedKeys` `JSONEncoder` output, or "null" if encoding fails."""
    try:
        return swiftjson.encode(value, sorted_keys=True)
    except (TypeError, ValueError):
        return "null"


class PackedItem:
    """A fetched `ProviderItem` kept as one `marshal` blob until the writer needs it; `unpack()` returns an equal
    item. Only the provider ID and kind stay unpacked, for `write_full`'s checks and parents-first order.

    PERFORMANCE: a full sync holds every item of every library until the scan check passes, as Swift does. As
    `ProviderItem`s that is about 30 small Python objects per item, and Python keeps most of the memory they used
    after the sync. One bytes object per item takes less than half as much and is freed whole."""

    __slots__ = ("id", "kind", "_data")

    def __init__(self, item: ProviderItem):
        self.id = item.id
        self.kind = item.kind
        self._data = marshal.dumps((
            item.title, item.sort_title, item.path, item.overview, item.year, item.premiere_date, item.official_rating,
            item.community_rating, item.critic_rating, item.series_id, item.season_id, item.season_number,
            item.episode_number, item.runtime_ticks, item.file_size, item.container,
            [(s.type, s.codec, s.codecTag, s.profile, s.language, s.title, s.width, s.height, s.channels,
              s.channelLayout, s.bitRate, s.isDefault) for s in item.streams],
            [(p.name, p.role, p.type) for p in item.people],
            item.genres, item.tags, item.studios, item.provider_ids, item.image_tag, item.date_added,
            (item.user_data.played, item.user_data.favorite, item.user_data.play_count, item.user_data.position_ticks,
             item.user_data.last_played)))

    def unpack(self) -> ProviderItem:
        (title, sort_title, path, overview, year, premiere_date, official_rating, community_rating, critic_rating,
         series_id, season_id, season_number, episode_number, runtime_ticks, file_size, container, streams, people,
         genres, tags, studios, provider_ids, image_tag, date_added, user_data) = marshal.loads(self._data)
        played, favorite, play_count, position_ticks, last_played = user_data
        return ProviderItem(
            id=self.id, kind=self.kind, title=title, sort_title=sort_title, path=path, overview=overview, year=year,
            premiere_date=premiere_date, official_rating=official_rating, community_rating=community_rating,
            critic_rating=critic_rating, series_id=series_id, season_id=season_id, season_number=season_number,
            episode_number=episode_number, runtime_ticks=runtime_ticks, file_size=file_size, container=container,
            streams=[ProviderStream(type=type_, codec=codec, codecTag=codec_tag, profile=profile, language=language,
                                    title=stream_title, width=width, height=height, channels=channels,
                                    channelLayout=layout, bitRate=bit_rate, isDefault=is_default)
                     for (type_, codec, codec_tag, profile, language, stream_title, width, height, channels, layout,
                          bit_rate, is_default) in streams],
            people=[ProviderPerson(name=name, role=role, type=kind) for name, role, kind in people],
            genres=genres, tags=tags, studios=studios, provider_ids=provider_ids, image_tag=image_tag,
            date_added=date_added,
            user_data=ProviderUserData(played=played, favorite=favorite, play_count=play_count,
                                       position_ticks=position_ticks, last_played=last_played))


def _unpacked(item: ProviderItem | PackedItem) -> ProviderItem:
    return item.unpack() if isinstance(item, PackedItem) else item


class LibraryWriter:
    """Swift `LibraryWriter`."""

    playable_kinds = (ProviderItemKind.movie, ProviderItemKind.episode, ProviderItemKind.video)

    @dataclass
    class ProbeCandidate:
        id: int
        provider_id: str

    @staticmethod
    def is_supported(library: ProviderLibrary) -> bool:
        return library.kind in (None, "mixed", "movies", "tvshows", "homevideos", "musicvideos")

    def __init__(self, db: Database, stamp: str):
        from primetime.sync.library_sync import SyncSummary
        self.db = db
        self.stamp = stamp
        self.summary = SyncSummary()
        self._local_ids: dict[str, int] = {}
        self._group_ids: dict[str, int] = {}
        self._touched_groups: set[int] = set()

    def release_lookups(self) -> None:
        """Forgets the provider-ID and video-group lookups built while writing. The probe and summary that follow a
        full write don't use them. PERFORMANCE: memory only; Swift keeps them for the writer's lifetime."""
        self._local_ids = {}
        self._group_ids = {}

    # MARK: Full and incremental writes

    def write_full(self, libraries: list[tuple[ProviderLibrary, list[ProviderItem] | list[PackedItem]]],
                   collections: list[ProviderCollection]) -> None:
        """`libraries` holds each library's items as `ProviderItem`s or as `PackedItem`s (what a full sync keeps)."""
        db = self.db
        # Empty responses can be a provider outage or a scan in progress. Preserve the last usable cache;
        # deliberate emptying can still arrive as explicit deletion events.
        if not libraries and db.query("SELECT id FROM libraries WHERE missing = 0 LIMIT 1"):
            raise ConfigurationError("Sync returned no libraries; cached library was preserved.")
        for library, items in libraries:
            if not items and db.query("""
                SELECT i.id FROM items i JOIN libraries l ON l.id = i.library_id
                WHERE l.provider_id = ? AND i.missing = 0 LIMIT 1
                """, library.id):
                raise ConfigurationError("Sync returned an empty cached library; cache was preserved.")
        fetched_ids = {item.id for _, items in libraries for item in items}
        library_ids: list[int] = []
        for library, items in libraries:
            library_id = self._upsert_library(library)
            library_ids.append(library_id)
            for item in self.parents_first(items):
                self._upsert_item(_unpacked(item), library, library_id, fetched_ids)
        placeholders = ",".join("?" for _ in library_ids)
        db.run(f"UPDATE libraries SET missing = 1 WHERE id NOT IN ({placeholders})", *library_ids)

        # Anything not seen in this run has gone from the provider.
        for row in db.query("SELECT id FROM items WHERE synced_at <> ? AND missing = 0", self.stamp):
            self._mark_missing(row.int("id"))
        seen_groups = list(self._group_ids.values())
        db.run(f"UPDATE video_groups SET missing = 1 WHERE id NOT IN ({','.join('?' for _ in seen_groups)})",
               *seen_groups)
        for row in db.query("SELECT id FROM video_groups"):
            self._touched_groups.add(row.int("id"))
        self._order_groups()
        VideoHierarchy.rebuild(db)
        self._write_collections(collections, full=True)

    def write_incremental(self, items: list[ProviderItem], removed: list[str],
                          collections: list[ProviderCollection]) -> bool:
        """Returns False when an item can't be placed (its series isn't cached), so the caller should run a full
        sync instead."""
        for provider_id in removed:
            rows = self.db.query("SELECT id FROM items WHERE provider_id = ?", provider_id)
            if rows:
                self._mark_missing(rows[0].int("id"))
        libraries = self.cached_libraries()
        fetched_ids = {item.id for item in items}
        for item in self.parents_first(items):
            if item.path is None:
                continue
            found = self.library(item.path, libraries)
            if found is None:
                continue
            library, library_id = found
            if item.series_id is not None and self._local_id(item.series_id) is None:
                return False
            if item.season_id is not None and self._local_id(item.season_id) is None:
                return False
            self._upsert_item(item, library, library_id, fetched_ids)
        roots = set(self._touched_groups)
        self._order_groups()
        VideoHierarchy.rebuild(self.db, roots=roots)
        self._write_collections(collections, full=True)
        return True

    def write_user_data(self, items: list[ProviderUserDataChange]) -> None:
        """A watch/progress event must never rewrite metadata, paths, grouping or file flags."""
        for item in items:
            data = item.user_data
            self.db.run("""
                UPDATE items SET played = ?, favorite = ?, play_count = ?, position_ticks = ?, last_played = ?,
                  favorited_at = CASE WHEN ? THEN COALESCE(favorited_at, ?) ELSE NULL END
                WHERE provider_id = ?
                """, data.played, data.favorite, data.play_count, data.position_ticks, data.last_played,
                        data.favorite, self.stamp, item.id)
            self.db.run("UPDATE video_groups SET favorite = ? WHERE provider_id = ?", data.favorite, item.id)

    @staticmethod
    def library(path: str, libraries: list[tuple[ProviderLibrary, int]]) -> tuple[ProviderLibrary, int] | None:
        """Swift `library(containing:in:)`: the library whose folder most specifically contains `path`."""
        best: tuple[ProviderLibrary, int] | None = None
        best_length = -1
        for entry in libraries:
            for location in entry[0].locations:
                folder = location[:-1] if location.endswith("/") else location
                if (path == folder or path.startswith(folder + "/")) and len(folder) > best_length:
                    best, best_length = entry, len(folder)
        return best

    @staticmethod
    def parents_first(items: list[Any]) -> list[Any]:
        """Series, then seasons, then everything else, each in fetched order (`ProviderItem`s or `PackedItem`s)."""
        rank = {ProviderItemKind.series: 0, ProviderItemKind.season: 1}
        return [item for _, item in sorted(enumerate(items), key=lambda pair: (rank.get(pair[1].kind, 2), pair[0]))]

    # MARK: Libraries and items

    def _upsert_library(self, library: ProviderLibrary) -> int:
        db = self.db
        locations = swiftjson.encode(library.locations)
        rows = db.query("SELECT id FROM libraries WHERE provider_id = ?", library.id)
        if rows:
            library_id = rows[0].int("id")
            db.run("UPDATE libraries SET name = ?, kind = ?, locations = ?, missing = 0 WHERE id = ?",
                   library.name, library.kind, locations, library_id)
            return library_id
        return db.insert("INSERT INTO libraries (provider_id, name, kind, locations) VALUES (?, ?, ?, ?)",
                         library.id, library.name, library.kind, locations)

    def cached_libraries(self) -> list[tuple[ProviderLibrary, int]]:
        result = []
        for row in self.db.query("SELECT id, provider_id, name, kind, locations FROM libraries WHERE missing = 0"):
            try:
                locations = swiftjson.decode(list[str], swiftjson.loads(row.string("locations") or "[]"))
            except swiftjson.DecodeError:
                locations = []
            result.append((ProviderLibrary(id=row.string("provider_id"), name=row.string("name"),
                                           kind=row.string("kind"), locations=locations), row.int("id")))
        return result

    def _local_id(self, provider_id: str) -> int | None:
        if provider_id in self._local_ids:
            return self._local_ids[provider_id]
        rows = self.db.query("SELECT id FROM items WHERE provider_id = ?", provider_id)
        local = rows[0].int("id") if rows else None
        if local is not None:
            self._local_ids[provider_id] = local
        return local

    def _group_id(self, placement: VideoGroupPlacement, library_id: int) -> int:
        if placement.path in self._group_ids:
            return self._group_ids[placement.path]
        db = self.db
        rows = db.query("SELECT id FROM video_groups WHERE path = ?", placement.path)
        if rows:
            group_id = rows[0].int("id")
            db.run("UPDATE video_groups SET name = ?, library_id = ?, missing = 0 WHERE id = ?",
                   placement.name, library_id, group_id)
        else:
            group_id = db.insert("INSERT INTO video_groups (library_id, name, path) VALUES (?, ?, ?)",
                                 library_id, placement.name, placement.path)
        db.run("UPDATE video_groups SET root_id = id, parent_id = NULL WHERE id = ?", group_id)
        self._group_ids[placement.path] = group_id
        return group_id

    def _upsert_item(self, item: ProviderItem, library: ProviderLibrary, library_id: int,
                     fetched_ids: set[str]) -> None:
        db = self.db
        rows = db.query("SELECT id, faststart, faststart_size, video_group_id FROM items WHERE provider_id = ?",
                        item.id)
        existing = rows[0] if rows else None
        if existing is None and item.path is not None:
            # Jellyfin derives IDs from paths and issues new ones when a library is re-created or a file moves. Keep
            # channel references: first by the same path, then by the same file name and size (a moved file).
            candidates = db.query(
                "SELECT id, provider_id, faststart, faststart_size, video_group_id FROM items "
                "WHERE path = ? AND kind = ? AND synced_at <> ?", item.path, item.kind.value, self.stamp)
            if not candidates and item.file_size is not None:
                name = "%/" + _like_escaped(last_path_component(item.path))
                candidates = db.query("""
                    SELECT id, provider_id, faststart, faststart_size, video_group_id FROM items
                    WHERE kind = ? AND file_size = ? AND path LIKE ? ESCAPE '\\' AND synced_at <> ?
                    """, item.kind.value, item.file_size, name, self.stamp)
            candidate = next((c for c in candidates if (c.string("provider_id") or "") not in fetched_ids), None)
            if candidate is not None:
                existing = candidate
                self.summary.relinked += 1

        previous = existing.int("video_group_id") if existing is not None else None
        if previous is not None:
            self._touched_groups.add(previous)
        group_id: int | None = None
        relative_path: str | None = None
        if item.kind is ProviderItemKind.video and library.is_video_library and item.path is not None:
            placement = video_group_placement(item.path, library)
            if placement is not None:
                group_id = self._group_id(placement, library_id)
                relative_path = placement.relative_path
                self._touched_groups.add(group_id)
        # A faststart result belongs to one file size; a replaced file is probed again.
        faststart = existing.bool("faststart") if existing is not None else None
        faststart_size = existing.int("faststart_size") if existing is not None else None
        if faststart_size is None or faststart_size != item.file_size:
            faststart = None
            faststart_size = None
        playable = item.kind in self.playable_kinds
        problems = Eligibility.problems(path=item.path, container=item.container, streams=item.streams,
                                        missing=False, faststart=faststart,
                                        runtime_ticks=item.runtime_ticks) if playable else []
        video = Eligibility.default_stream("Video", item.streams)
        audio = Eligibility.default_stream("Audio", item.streams)

        columns: list[tuple[str, Any]] = [
            ("provider_id", item.id), ("kind", item.kind.value), ("library_id", library_id), ("path", item.path),
            ("title", item.title), ("sort_title", self._sort_title(item)), ("overview", item.overview),
            ("year", item.year), ("premiere_date", item.premiere_date), ("official_rating", item.official_rating),
            ("community_rating", item.community_rating), ("critic_rating", item.critic_rating),
            ("series_id", self._local_id(item.series_id) if item.series_id is not None else None),
            ("season_id", self._local_id(item.season_id) if item.season_id is not None else None),
            ("season_number", item.season_number), ("episode_number", item.episode_number),
            ("video_group_id", group_id), ("relative_path", relative_path),
            ("runtime_ticks", item.runtime_ticks), ("file_size", item.file_size), ("container", item.container),
            ("video_codec", video.codec if video else None), ("video_profile", video.profile if video else None),
            ("width", video.width if video else None), ("height", video.height if video else None),
            ("audio_codec", audio.codec if audio else None), ("audio_channels", audio.channels if audio else None),
            ("streams", _sorted_json(item.streams)), ("people", _sorted_json(item.people)),
            ("genres", _sorted_json(item.genres)), ("tags", _sorted_json(item.tags)),
            ("studios", _sorted_json(item.studios)), ("provider_ids", _sorted_json(item.provider_ids)),
            ("image_tag", item.image_tag), ("date_added", item.date_added),
            ("played", item.user_data.played), ("favorite", item.user_data.favorite),
            ("play_count", item.user_data.play_count), ("position_ticks", item.user_data.position_ticks),
            ("last_played", item.user_data.last_played), ("missing", False),
            ("problems", ",".join(problem.value for problem in problems)),
            ("faststart", faststart), ("faststart_size", faststart_size), ("synced_at", self.stamp),
        ]
        values = [value for _, value in columns]
        existing_id = existing.int("id") if existing is not None else None
        if existing_id is not None:
            assignments = ", ".join(f"{name} = ?" for name, _ in columns)
            db.run(f"UPDATE items SET {assignments} WHERE id = ?", *values, existing_id)
            local_id = existing_id
        else:
            names = ", ".join(name for name, _ in columns)
            placeholders = ", ".join("?" for _ in columns)
            local_id = db.insert(f"INSERT INTO items ({names}) VALUES ({placeholders})", *values)
        self._local_ids[item.id] = local_id
        # Jellyfin doesn't say when something became a favorite, so the first sync that sees it does.
        db.run("UPDATE items SET favorited_at = CASE WHEN favorite = 1 THEN COALESCE(favorited_at, ?) ELSE NULL END "
               "WHERE id = ?", self.stamp, local_id)

    @staticmethod
    def _sort_title(item: ProviderItem) -> str:
        # Jellyfin's SortName drops articles and pads numbers; fine for titles, but video groups sort by filename
        # separately.
        return (item.sort_title if item.sort_title else item.title).lower()

    def _mark_missing(self, local_id: int) -> None:
        rows = self.db.query("SELECT kind, problems, video_group_id FROM items WHERE id = ?", local_id)
        if not rows:
            return
        row = rows[0]
        problems = {problem for raw in (row.string("problems") or "").split(",") if raw
                    if (problem := MediaProblem.parse(raw)) is not None}
        if row.string("kind") in {kind.value for kind in self.playable_kinds}:
            problems.add(MediaProblem.missing)
        self.db.run("UPDATE items SET missing = 1, problems = ?, group_order = NULL WHERE id = ?",
                    ",".join(problem.value for problem in MediaProblem.in_order(problems)), local_id)
        group = row.int("video_group_id")
        if group is not None:
            self._touched_groups.add(group)
        self.summary.missing += 1

    def _order_groups(self) -> None:
        """Numbers each group's present videos by filename."""
        for group in self._touched_groups:
            rows = self.db.query("SELECT id, relative_path FROM items WHERE video_group_id = ? AND missing = 0", group)
            by_path: dict[str, int] = {}
            for row in rows:
                by_path.setdefault(row.string("relative_path") or "", row.int("id"))
            for index, path in enumerate(video_group_order(list(by_path))):
                self.db.run("UPDATE items SET group_order = ? WHERE id = ?", index, by_path[path])
        self._touched_groups = set()

    # MARK: Collections

    def _write_collections(self, collections: list[ProviderCollection], full: bool) -> None:
        db = self.db
        seen: list[int] = []
        for collection in collections:
            sort_title = (collection.sort_title if collection.sort_title is not None else collection.title).lower()
            rows = db.query("SELECT id FROM provider_collections WHERE provider_id = ?", collection.id)
            if rows:
                collection_id = rows[0].int("id")
                db.run("UPDATE provider_collections SET title = ?, sort_title = ?, overview = ?, image_tag = ?, "
                       "missing = 0 WHERE id = ?", collection.title, sort_title, collection.overview,
                       collection.image_tag, collection_id)
            else:
                collection_id = db.insert(
                    "INSERT INTO provider_collections (provider_id, title, sort_title, overview, image_tag) "
                    "VALUES (?, ?, ?, ?, ?)", collection.id, collection.title, sort_title, collection.overview,
                    collection.image_tag)
            seen.append(collection_id)
            db.run("DELETE FROM provider_collection_items WHERE collection_id = ?", collection_id)
            position = 0
            for member in collection.item_ids:
                item_id = self._local_id(member)
                if item_id is None:
                    continue
                db.run("INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (?, ?, ?)",
                       collection_id, position, item_id)
                position += 1
        if full:
            db.run(f"UPDATE provider_collections SET missing = 1 WHERE id NOT IN ({','.join('?' for _ in seen)})",
                   *seen)

    # MARK: Faststart

    def probe_candidates(self) -> list[LibraryWriter.ProbeCandidate]:
        """Present, direct-playable items whose faststart state is unknown for their current file size."""
        candidates = []
        for row in self.db.query("""
            SELECT id, provider_id, problems, path FROM items
            WHERE kind IN ('movie', 'episode', 'video') AND missing = 0 AND faststart IS NULL
            ORDER BY id
            """):
            problems = [problem for raw in (row.string("problems") or "").split(",") if raw
                        if (problem := MediaProblem.parse(raw)) is not None]
            if any(problem.blocks_playback for problem in problems) or not Eligibility.mp4_path(row.string("path")):
                continue
            candidates.append(LibraryWriter.ProbeCandidate(id=row.int("id"), provider_id=row.string("provider_id")))
        return candidates

    def record_probe(self, item_id: int, result: FaststartProbe.Result) -> None:
        rows = self.db.query("SELECT path, container, streams, missing, file_size, runtime_ticks FROM items "
                             "WHERE id = ?", item_id)
        if not rows:
            return
        row = rows[0]
        try:
            streams = swiftjson.decode(list[ProviderStream], swiftjson.loads(row.string("streams") or "[]"))
        except swiftjson.DecodeError:
            streams = []
        problems = Eligibility.problems(path=row.string("path"), container=row.string("container"), streams=streams,
                                        missing=row.bool("missing") or False, faststart=result.faststart,
                                        runtime_ticks=row.int("runtime_ticks"))
        size = row.int("file_size")
        if size is None:
            size = result.file_size
        self.db.run("UPDATE items SET faststart = ?, faststart_size = ?, file_size = ?, problems = ? WHERE id = ?",
                    result.faststart, size, size, ",".join(problem.value for problem in problems), item_id)

    # MARK: Summary

    def counts(self, summary: Any) -> Any:
        """A copy of `summary` (a `SyncSummary`) with the cache's current counts."""
        import dataclasses
        summary = dataclasses.replace(summary)
        db = self.db
        for row in db.query("SELECT kind, COUNT(*) AS n FROM items WHERE missing = 0 GROUP BY kind"):
            n = row.int("n") or 0
            kind = row.string("kind")
            if kind == "movie":
                summary.movies = n
            elif kind == "series":
                summary.series = n
            elif kind == "episode":
                summary.episodes = n
            elif kind == "video":
                summary.videos = n

        def count(sql: str) -> int:
            rows = db.query(sql)
            return (rows[0].int("n") if rows else None) or 0

        summary.videoGroups = count("SELECT COUNT(*) AS n FROM video_groups WHERE missing = 0")
        summary.collections = count("SELECT COUNT(*) AS n FROM provider_collections WHERE missing = 0")
        summary.flagged = count("SELECT COUNT(*) AS n FROM items WHERE problems NOT IN ('', 'faststart')")
        summary.slow = count("SELECT COUNT(*) AS n FROM items WHERE problems = 'faststart'")
        return summary
