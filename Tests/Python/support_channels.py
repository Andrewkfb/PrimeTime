"""Shared fixtures for the channel, guide and playout tests (Swift `playoutFixture()` and friends)."""
from __future__ import annotations

import functools
import gzip
import importlib
import os
import unittest
from collections.abc import Callable
from typing import Any

from primetime.database.sqlite import Database

#: Reference values printed by the Swift server (a scratch probe run against `FIXTURE_SQL` with TZ=America/New_York),
#: gzipped: about 9 MB of airings, cursors and guide JSON as text.
VECTORS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "channels_swift_vectors.txt.gz")

#: A synthetic library, shared verbatim with the Swift probe that produced the vectors. No private data.
FIXTURE_SQL = """
INSERT INTO libraries (id, provider_id, name, kind, locations) VALUES
  (1, 'lib-movies', 'Movies', 'movies', '["/media/Movies"]'),
  (2, 'lib-shows', 'Shows', 'tvshows', '["/media/Shows"]'),
  (3, 'lib-videos', 'Videos', 'homevideos', '["/media/Videos"]');
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, year, premiere_date, date_added,
                   runtime_ticks, problems, missing, synced_at, overview, official_rating) VALUES
  (1, 'm1', 'movie', 1, '/media/Movies/Heat (1995).mp4', 'Heat', 'heat', 1995, '1995-12-15T00:00:00.0000000Z',
   '2020-01-02T00:00:00.0000000Z', 102000000000, 'faststart', 0, 'fixture', 'A <heist> & more.', 'R'),
  (2, 'm2', 'movie', 1, '/media/Movies/Alien.avi', 'Alien', 'alien', 1979, NULL, NULL, 70000000000, 'container', 0,
   'fixture', NULL, NULL),
  (3, 'm3', 'movie', 1, '/media/Movies/Arrival.mp4', 'Arrival', 'arrival', 2016, NULL, '2019-05-05T00:00:00.0000000Z',
   69600000000, '', 0, 'fixture', NULL, 'PG-13'),
  (4, 'm4', 'movie', 1, '/media/Movies/Zeta.mp4', 'Zeta', 'zeta', NULL, NULL, '2021-03-03T00:00:00.0000000Z',
   54004999999, '', 0, 'fixture', NULL, NULL),
  (5, 'm5', 'movie', 1, '/media/Movies/Gone.mp4', 'Gone', 'gone', 2001, NULL, NULL, 60000000000, '', 1, 'fixture',
   NULL, NULL),
  (10, 's1', 'series', 2, '/media/Shows/Lost', 'Lost', 'lost', 2004, '2004-09-22T00:00:00.0000000Z', NULL, NULL, '',
   0, 'fixture', NULL, NULL),
  (20, 's2', 'series', 2, '/media/Shows/Omega', 'Ω Show', 'omega show', NULL, NULL, NULL, NULL, '', 0, 'fixture',
   NULL, NULL);
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, series_id, season_number,
                   episode_number, premiere_date, runtime_ticks, synced_at) VALUES
  (12, 'e1', 'episode', 2, '/media/Shows/Lost/S01/Lost S01E01.mp4', 'Pilot (Part 1)', 'pilot (part 1)', 10, 1, 1,
   '2004-09-22T00:00:00.0000000Z', 25800000000, 'fixture'),
  (13, 'e2', 'episode', 2, '/media/Shows/Lost/S01/Lost S01E02.mp4', 'Pilot (Part 2)', 'pilot (part 2)', 10, 1, 2,
   '2004-09-29T00:00:00.0000000Z', 25200000000, 'fixture'),
  (14, 'e3', 'episode', 2, '/media/Shows/Lost/S01/Lost S01E03.mp4', 'Tabula Rasa', 'tabula rasa', 10, 1, 3,
   '2004-10-06T00:00:00.0000000Z', 25500000000, 'fixture'),
  (15, 'e4', 'episode', 2, '/media/Shows/Lost/S02/Lost S02E01.mp4', 'Man of Science', 'man of science', 10, 2, 1,
   '2005-09-21T00:00:00.0000000Z', 26100000000, 'fixture'),
  (16, 'e5', 'episode', 2, '/media/Shows/Lost/S02/Lost S02E02.mp4', 'Orientation', 'orientation', 10, 2, 2,
   '2005-09-28T00:00:00.0000000Z', 25900000000, 'fixture'),
  (17, 'e6', 'episode', 2, '/media/Shows/Lost/S00/Special.mp4', 'Special', 'special', 10, 0, 1, NULL, 18000000000,
   'fixture'),
  (21, 'o1', 'episode', 2, '/media/Shows/Omega/S01/One.mp4', 'Ünïcode - Part 1', 'unicode 1', 20, 1, 1, NULL,
   13000000000, 'fixture'),
  (22, 'o2', 'episode', 2, '/media/Shows/Omega/S01/Two.mp4', 'Ünïcode - Part 2', 'unicode 2', 20, 1, 2, NULL,
   13100000000, 'fixture'),
  (23, 'o3', 'episode', 2, '/media/Shows/Omega/S01/Three.mp4', 'Ending', 'ending', 20, 1, NULL, NULL, 12900000000,
   'fixture');
INSERT INTO video_groups (id, library_id, name, path, parent_id, root_id) VALUES
  (1, 3, 'Course', '/media/Videos/Course', NULL, 1),
  (2, 3, 'Extras', '/media/Videos/Course/Extras', 1, 1),
  (3, 3, 'Videos', '/media/Videos', NULL, 3);
INSERT INTO items (id, provider_id, kind, library_id, path, title, sort_title, video_group_id, relative_path,
                   group_order, runtime_ticks, date_added, synced_at) VALUES
  (30, 'v1', 'video', 3, '/media/Videos/Course/Extras/1 One.mp4', '1 One', '1 one', 1, 'Extras/1 One.mp4', 0,
   900000000, '2022-01-01T00:00:00.0000000Z', 'fixture'),
  (31, 'v2', 'video', 3, '/media/Videos/Course/2 Two.mp4', '2 Two', '2 two', 1, '2 Two.mp4', 1, 1200000000,
   '2022-01-02T00:00:00.0000000Z', 'fixture'),
  (32, 'v10', 'video', 3, '/media/Videos/Course/10 Ten.mp4', '10 Ten', '10 ten', 1, '10 Ten.mp4', 2, 450000000,
   '2022-01-03T00:00:00.0000000Z', 'fixture'),
  (33, 'vr', 'video', 3, '/media/Videos/Root.mp4', 'Root', 'root', 3, 'Root.mp4', 0, 3000000000,
   '2022-01-04T00:00:00.0000000Z', 'fixture'),
  (34, 'vs', 'video', 3, '/media/Videos/Short.mp4', 'Short', 'short', 3, 'Short.mp4', 1, 5000000,
   '2022-01-05T00:00:00.0000000Z', 'fixture');
INSERT INTO provider_collections (id, provider_id, title, sort_title) VALUES (1, 'c1', 'Favourites', 'favourites');
INSERT INTO provider_collection_items (collection_id, position, item_id) VALUES (1, 0, 3), (1, 1, 20), (1, 2, 1),
  (1, 3, 2);
INSERT INTO channel_groups (id, name) VALUES (1, 'Movies'), (2, 'kids');
"""


def fixture_database() -> Database:
    """A migrated in-memory database holding `FIXTURE_SQL`."""
    db = Database(":memory:")
    db.migrate()
    db.execute(FIXTURE_SQL)
    return db


def importable(*modules: str) -> bool:
    for module in modules:
        try:
            importlib.import_module(module)
        except ImportError:
            return False
    return True


def requires(*modules: str) -> Callable[[Any], Any]:
    """Skips a test until another agent's modules can be imported."""
    missing = [module for module in modules if not importable(module)]
    return unittest.skipIf(bool(missing), f"needs {', '.join(missing)}")


@functools.cache
def read_vectors() -> dict[str, list[str]]:
    """Sections of the Swift vector file: `## name` headers followed by lines."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    with gzip.open(VECTORS, "rt", encoding="utf-8", newline="") as handle:
        for line in handle.read().split("\n"):
            if line.startswith("## "):
                current = sections.setdefault(line[3:], [])
            elif current is not None:
                current.append(line)
    for lines in sections.values():
        while lines and lines[-1] == "":
            lines.pop()
    return sections


class TestClock:
    """A clock tests can move (Swift `TestClock`). Returns Unix seconds."""

    def __init__(self, seconds: float):
        self.seconds = float(seconds)

    def __call__(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


def new_york() -> Any:
    from primetime.programming.schedule_day import Calendar
    return Calendar.named("America/New_York")


def playout_services(db: Database, provider: Any = None, clock: TestClock | None = None,
                     config_directory: str | None = None) -> Any:
    """`AppServices` wired the way Swift's initializer does: a sync refreshes playout afterwards."""
    from primetime.app import AppServices
    from primetime.programming.playout_service import PlayoutService
    from primetime.sync.library_sync import LibrarySync

    clock = clock or TestClock(1_800_000_000 + 600)
    playout = PlayoutService(db, calendar=new_york(), now=clock)
    services = AppServices(db=db, provider=provider, playout=playout)
    if config_directory is not None:
        services.config_directory = config_directory
    services.sync = LibrarySync(db, provider, after_user_data=playout.refresh_all, after_sync=playout.refresh_all)
    return services


def playout_fixture(case: unittest.TestCase) -> tuple[Database, Any, Any, TestClock]:
    """Swift `playoutFixture()`: the sample library synced from a fake provider, a New York calendar and a clock
    ten minutes past 1_800_000_000."""
    from support import scratch, test_database
    from support_library import FakeProvider, sample_library

    db = test_database()
    provider = FakeProvider()
    sample_library(provider)
    clock = TestClock(1_800_000_000 + 600)
    services = playout_services(db, provider, clock, scratch(case))
    services.sync.run_full("test")
    return db, provider, services, clock


def channel_router(services: Any, library: bool = False) -> Any:
    """The channel routes (and optionally the library routes) under `/api`."""
    from primetime.channels.channel_routes import add_channel_routes
    from primetime.web import Router

    router = Router()
    api = router.group("api")
    if library:
        from primetime.library.library_routes import add_library_routes
        add_library_routes(api, services)
    add_channel_routes(api, services)
    return router


def item_id(db: Database, provider_id: str) -> int:
    rows = db.query("SELECT id FROM items WHERE provider_id = ?", provider_id)
    assert rows, "missing fixture item"
    return rows[0].int("id")  # type: ignore[return-value]
