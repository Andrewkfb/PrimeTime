"""Shared fixtures for the Smart Rule and collection tests (Swift `item(...)` in RuleTests, `sampleLibrary` as the
sync writes it, and service stubs). Synthetic data only."""
from __future__ import annotations

import importlib
import os
import tempfile
import threading
import unittest
from typing import Any

from primetime.database.sqlite import Database


def importable(*modules: str) -> bool:
    for module in modules:
        try:
            importlib.import_module(module)
        except ImportError:
            return False
    return True


def requires(*modules: str):
    """Skips a test (or class) until other areas' modules exist."""
    missing = [module for module in modules if not importable(module)]
    return unittest.skipIf(bool(missing), f"waiting for {', '.join(missing)}")


#: Modules from the channels and library areas that collections and the rule index need.
CORE = ("primetime.programming.program_list", "primetime.core.logos")
INDEX = ("primetime.sync.personal_data_cache", "primetime.library.library_sql", "primetime.providers.library_provider")
CHANNELS = ("primetime.channels.channel_store",)
ARTWORK = ("primetime.operations.artwork",)


def rule_item(id: int, kind: str, title: str, series: int | None = None, genres: list[str] | None = None,  # noqa: A002
              year: int | None = None, minutes: float | None = None, played: bool = False,
              labels: list[str] | None = None, cast: list[str] | None = None, added: float | None = None,
              season: int | None = None, episode: int | None = None) -> Any:
    """Swift `item(...)` in RuleTests.swift."""
    from primetime.rules.rule_engine import RuleItem

    return RuleItem(
        id=id, kind=kind, title=title, sort_title=title.lower(), series_id=series,
        series_title=title if kind == "series" else ("Cheers" if series is not None else None),
        series_sort_title="cheers", video_group_id=None, group_order=None, season=season, episode=episode, year=year,
        runtime_minutes=minutes, genres=genres or [], labels=labels or [], tech_tags=["HD", "Stereo"], studios=[],
        content_rating=None, score=None, critic_score=None, overview="", cast=cast or [], directors=[], writers=[],
        producers=[], folders=[], library="Movies", resolution="1080p", audio_channels=2.0, audio_codec="aac",
        audio_languages=["eng", "English"], subtitle_languages=[], filename=None, favorite=False, played=played,
        date_added=added, released=None, last_played=None, favorited_at=None, playable=kind != "series")


def index_of(items: list[Any], episodes_by_series: dict[int, list[int]] | None = None,
             videos_by_group: dict[int, list[int]] | None = None) -> Any:
    from primetime.rules.rule_engine import RuleIndex

    return RuleIndex(items=items, by_id={item.id: offset for offset, item in enumerate(items)},
                     episodes_by_series=episodes_by_series or {}, videos_by_group=videos_by_group or {})


#: The synced state of Swift's `sampleLibrary` (SyncTests.swift) after a full sync: Heat (needs faststart, still
#: playable), Alien (AVI, not playable), Lost with its pilot, and a Course folder with an Extras subfolder plus a loose
#: video. Video groups are nested the way migration 8 and the sync leave them.
SAMPLE_LIBRARY_SQL = """
INSERT INTO libraries (id, provider_id, name, kind, locations) VALUES
  (1, 'lib-movies', 'Movies', 'movies', '["/media/Movies"]'),
  (2, 'lib-shows', 'Shows', 'tvshows', '["/media/Shows"]'),
  (3, 'lib-videos', 'Videos', 'homevideos', '["/media/Videos"]');
INSERT INTO video_groups (id, library_id, name, path, parent_id, root_id) VALUES
  (1, 3, 'Course', '/media/Videos/Course', NULL, 1),
  (2, 3, 'Videos', '/media/Videos', NULL, 2),
  (3, 3, 'Extras', '/media/Videos/Course/Extras', 1, 1);
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, year, genres, runtime_ticks, container,
                   problems, faststart, synced_at) VALUES
  (1, 'm1', 'movie', 1, '/media/Movies/Heat (1995).mp4', 'Heat', 'heat', 1995, '["Crime","Drama"]', 600000000, 'mp4',
   'faststart', 0, 'fixture'),
  (2, 'm2', 'movie', 1, '/media/Movies/Alien.avi', 'Alien', 'alien', NULL, '[]', 600000000, 'avi', 'container', NULL,
   'fixture');
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, synced_at) VALUES
  (3, 's1', 'series', 2, '/media/Shows/Lost', 'Lost', 'lost', 'fixture');
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, series_id, season_number, synced_at) VALUES
  (4, 'se1', 'season', 2, '/media/Shows/Lost/S01', 'Season 1', 'season 1', 3, 1, 'fixture');
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, series_id, season_id, season_number,
                   episode_number, runtime_ticks, container, faststart, synced_at) VALUES
  (5, 'e1', 'episode', 2, '/media/Shows/Lost/S01/Lost S01E01.mp4', 'Pilot', 'pilot', 3, 4, 1, 1, 600000000, 'mp4', 1,
   'fixture');
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, video_group_id, relative_path, group_order,
                   runtime_ticks, container, faststart, synced_at) VALUES
  (6, 'v10', 'video', 3, '/media/Videos/Course/10 Ten.mp4', '10 Ten.mp4', '10 ten.mp4', 1, '10 Ten.mp4', 2, 600000000,
   'mp4', 1, 'fixture'),
  (7, 'v2', 'video', 3, '/media/Videos/Course/2 Two.mp4', '2 Two.mp4', '2 two.mp4', 1, '2 Two.mp4', 1, 600000000, 'mp4',
   1, 'fixture'),
  (8, 'v1', 'video', 3, '/media/Videos/Course/Extras/1 One.mp4', '1 One.mp4', '1 one.mp4', 1, 'Extras/1 One.mp4', 0,
   600000000, 'mp4', 1, 'fixture'),
  (9, 'vr', 'video', 3, '/media/Videos/Root.mp4', 'Root.mp4', 'root.mp4', 2, 'Root.mp4', 0, 600000000, 'mp4', 1,
   'fixture');
INSERT INTO provider_collections (id, provider_id, title, sort_title) VALUES (1, 'c1', 'Favourites', 'favourites');
INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (1, 0, 1), (1, 1, 3);
"""


#: The library area's sync and fake provider (Swift `sampleLibrary` + `LibrarySync.runFull`).
SYNC = ("primetime.sync.library_sync", "support_library")


def sample_database() -> Database:
    """Swift `playoutFixture()`'s database: `sampleLibrary` written by a real full sync when the library area is
    importable, else `SAMPLE_LIBRARY_SQL` (the same rows the rule and collection code reads, minus audio streams)."""
    db = Database(":memory:")
    db.migrate()
    if importable(*SYNC):
        from primetime.sync.library_sync import LibrarySync
        from support_library import FakeProvider, sample_library

        provider = FakeProvider()
        sample_library(provider)
        LibrarySync(db, provider).run_full(trigger="test")
    else:
        db.execute(SAMPLE_LIBRARY_SQL)
    return db


def item_id(db: Database, provider_id: str) -> int:
    """Swift `itemID(_:_:)`."""
    return db.query("SELECT id FROM items WHERE provider_id = ?", provider_id)[0].int("id")


class StubPlayout:
    """Records the playout rebuilds collection routes ask for."""

    def __init__(self) -> None:
        self.rebuilt: list[Any] = []

    def rebuild(self, channel_id: int | None = None, context: Any = None, reset_start: bool = True, *,
                channel_ids: list[int] | None = None) -> None:
        self.rebuilt.append(channel_ids if channel_ids is not None else channel_id)

    def today(self) -> str:
        return "2026-10-20"


class StubProvider:
    """A `LibraryProvider` stand-in for publishing: an in-memory mirror like Jellyfin's, movie/series only."""

    def __init__(self, server_id: str = "server-fixture", fail_with: Exception | None = None):
        self.server_id = server_id
        self.fail_with = fail_with
        self.members: set[str] = set()
        self.creates = 0
        self.writes = 0
        self.titles: list[str] = []
        self._lock = threading.Lock()

    def collection_publishing_info(self) -> Any:
        from primetime.providers.library_provider import CollectionPublishingInfo

        if self.fail_with is not None:
            raise self.fail_with
        return CollectionPublishingInfo(server_id=self.server_id, version="10.11.0", supported_kinds={"movie", "series"})

    def mirror_collection(self, marker: str, remote_id: str | None, title: str, item_ids: list[str]) -> str:
        with self._lock:
            if remote_id is None:
                self.creates += 1
            if set(item_ids) != self.members:
                self.writes += 1
            self.members = set(item_ids)
            self.titles.append(title)
            return "mirror"

    def web_url(self, item_id: str) -> str:
        return f"http://fake/web/#/details?id={item_id}"


class Services:
    """The `AppServices` fields the rule and collection routes use."""

    def __init__(self, db: Database, provider: Any = None, publisher: Any = None, playout: Any = None,
                 config_directory: str | None = None):
        self.db = db
        self.provider = provider
        self.playout = playout if playout is not None else StubPlayout()
        self.config_directory = config_directory or tempfile.gettempdir()
        if publisher is None:
            from primetime.collections.collection_publishing import CollectionPublisher
            publisher = CollectionPublisher(db, provider)
        self.publisher = publisher

    def image_path(self, file: str) -> str:
        return os.path.join(self.config_directory, "images", file)


def router_for(services: Services, *, rules: bool = True, collections: bool = True, publications: bool = False) -> Any:
    from primetime.web import Router

    router = Router()
    api = router.group("api")
    if rules:
        from primetime.rules.rule_routes import add_rule_routes
        add_rule_routes(api, services)
    if collections:
        from primetime.collections.collection_routes import add_collection_routes
        add_collection_routes(api, services)
    if publications:
        from primetime.collections.collection_publishing import add_publication_routes
        add_publication_routes(api, services)
    return router
