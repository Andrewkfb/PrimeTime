"""Shared fixtures for the library, sync and Jellyfin tests (Swift `FakeProvider`, `sampleLibrary`, `mp4`, ...)."""
from __future__ import annotations

import copy
import importlib
import threading
import unittest
import urllib.parse
import urllib.request
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from primetime.database.sqlite import Database
from primetime.library.batch_edit import MetadataField
from primetime.library.batch_undo import BatchEditor
from primetime.providers.jellyfin_client import HTTPResult, JellyfinError
from primetime.providers.library_provider import (
    LibraryProvider,
    ProviderCollection,
    ProviderItem,
    ProviderItemKind,
    ProviderLibrary,
    ProviderLibraryScan,
    ProviderStream,
    ProviderVideoFolder,
    RangeRead,
)
from primetime.sync.library_sync import LibrarySync
from primetime.sync.video_groups import last_path_component
from primetime.web import Router


def importable(*modules: str) -> bool:
    for module in modules:
        try:
            importlib.import_module(module)
        except ImportError:
            return False
    return True


def requires(*modules: str) -> Callable[[Any], Any]:
    """Skips a test until another area's modules exist."""
    return unittest.skipUnless(importable(*modules), "needs " + ", ".join(modules))


class FakeProvider(LibraryProvider):
    """An in-memory provider. Files are byte arrays served through `read_bytes`, like Jellyfin's static stream.
    Items are copied in and out, like Swift value types."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._libraries: list[ProviderLibrary] = []
        self._items: dict[str, list[ProviderItem]] = {}
        self._collections: list[ProviderCollection] = []
        self._files: dict[str, bytes] = {}
        self._pending_scans: list[ProviderLibraryScan] = []
        self.range_reads = 0

    def set(self, libraries: list[ProviderLibrary], items: dict[str, list[ProviderItem]],
            collections: list[ProviderCollection] | None = None, files: dict[str, bytes] | None = None) -> None:
        with self._lock:
            self._libraries = copy.deepcopy(libraries)
            self._items = copy.deepcopy(items)
            self._collections = copy.deepcopy(collections or [])
            self._files.update(files or {})

    def remove(self, item_id: str) -> None:
        with self._lock:
            self._items = {key: [i for i in value if i.id != item_id] for key, value in self._items.items()}

    def set_scans(self, scans: list[ProviderLibraryScan]) -> None:
        with self._lock:
            self._pending_scans = list(scans)

    def library_scan(self) -> ProviderLibraryScan | None:
        with self._lock:
            return self._pending_scans.pop(0) if self._pending_scans else None

    def libraries(self) -> list[ProviderLibrary]:
        with self._lock:
            return copy.deepcopy(self._libraries)

    def items_in(self, library: ProviderLibrary) -> list[ProviderItem]:
        with self._lock:
            return copy.deepcopy(self._items.get(library.id, []))

    def items(self, ids: list[str]) -> list[ProviderItem]:
        with self._lock:
            return copy.deepcopy([i for value in self._items.values() for i in value if i.id in ids])

    def collections(self) -> list[ProviderCollection]:
        with self._lock:
            return copy.deepcopy(self._collections)

    def video_folders(self, library: ProviderLibrary) -> list[ProviderVideoFolder]:
        return []

    def web_url(self, item_id: str) -> str:
        return f"http://fake/web/#/details?id={item_id}"

    def edit_item(self, item_id: str, edits: list[Any]) -> None:
        """Edits change the in-memory items, as Jellyfin would."""
        with self._lock:
            for value in self._items.values():
                for item in value:
                    if item.id != item_id:
                        continue
                    for edit in edits:
                        if edit.field is MetadataField.genres:
                            item.genres = edit.apply(item.genres)
                        elif edit.field is MetadataField.tags:
                            item.tags = edit.apply(item.tags)
                        elif edit.field is MetadataField.studios:
                            item.studios = edit.apply(item.studios)
                        else:
                            item.official_rating = None if edit.op == "clear" else (edit.values or [None])[0]

    def image(self, item_id: str, tag: str | None, max_height: int) -> tuple[bytes, str] | None:
        return b"\xff\xd8", "image/jpeg"

    def read_bytes(self, item_id: str, byte_range: tuple[int, int]) -> RangeRead:
        with self._lock:
            self.range_reads += 1
            file = self._files.get(item_id)
            if file is None:
                raise JellyfinError.http_status(404)
            size = len(file)
            lower, upper = byte_range
            if lower >= size:
                return RangeRead(data=b"", total_size=size)
            return RangeRead(data=file[lower:min(upper, size - 1) + 1], total_size=size)


def mp4(boxes: list[tuple[str, int]]) -> bytes:
    """An MP4-like byte layout from (type, size) boxes; payloads are zeros."""
    return b"".join(size.to_bytes(4, "big") + kind.encode() + bytes(size - 8) for kind, size in boxes)


FAST_FILE = mp4([("ftyp", 24), ("moov", 40), ("mdat", 64)])
SLOW_FILE = mp4([("ftyp", 24), ("free", 8), ("mdat", 64), ("moov", 40)])


def video(item_id: str, path: str, size: int | None = None, streams: list[ProviderStream] | None = None) -> ProviderItem:
    return ProviderItem(
        id=item_id, kind=ProviderItemKind.video, title=last_path_component(path), path=path,
        runtime_ticks=600_000_000, file_size=size if size is not None else len(FAST_FILE), container="mp4",
        streams=streams if streams is not None else [ProviderStream(type="Video", codec="h264", isDefault=True),
                                                     ProviderStream(type="Audio", codec="aac", isDefault=True)])


MOVIES = ProviderLibrary(id="lib-movies", name="Movies", kind="movies", locations=["/media/Movies"])
SHOWS = ProviderLibrary(id="lib-shows", name="Shows", kind="tvshows", locations=["/media/Shows"])
VIDEOS = ProviderLibrary(id="lib-videos", name="Videos", kind="homevideos", locations=["/media/Videos"])
MUSIC = ProviderLibrary(id="lib-music", name="Music", kind="music", locations=["/media/Music"])


def sample_library(provider: FakeProvider) -> None:
    movie = video("m1", "/media/Movies/Heat (1995).mp4", size=len(SLOW_FILE))
    movie.kind = ProviderItemKind.movie
    movie.title = "Heat"
    movie.genres = ["Crime", "Drama"]
    movie.year = 1995
    unsupported = video("m2", "/media/Movies/Alien.avi")
    unsupported.kind = ProviderItemKind.movie
    unsupported.title = "Alien"
    unsupported.container = "avi"
    series = ProviderItem(id="s1", kind=ProviderItemKind.series, title="Lost", path="/media/Shows/Lost")
    season = ProviderItem(id="se1", kind=ProviderItemKind.season, title="Season 1", path="/media/Shows/Lost/S01",
                          series_id="s1", season_number=1)
    episode = video("e1", "/media/Shows/Lost/S01/Lost S01E01.mp4")
    episode.kind = ProviderItemKind.episode
    episode.title = "Pilot"
    episode.series_id = "s1"
    episode.season_id = "se1"
    episode.season_number = 1
    episode.episode_number = 1
    provider.set(
        libraries=[MOVIES, SHOWS, VIDEOS, MUSIC],
        items={
            "lib-movies": [movie, unsupported],
            # Episodes before their series, as a provider might return them.
            "lib-shows": [episode, season, series],
            "lib-videos": [
                video("v10", "/media/Videos/Course/10 Ten.mp4"),
                video("v2", "/media/Videos/Course/2 Two.mp4"),
                video("v1", "/media/Videos/Course/Extras/1 One.mp4"),
                video("vr", "/media/Videos/Root.mp4"),
            ],
        },
        collections=[ProviderCollection(id="c1", title="Favourites", item_ids=["m1", "s1", "unknown"])],
        files={"m1": SLOW_FILE, "e1": FAST_FILE, "v10": FAST_FILE, "v2": FAST_FILE, "v1": FAST_FILE, "vr": FAST_FILE})


def library_services(db: Database, provider: LibraryProvider | None, webhook_secret: str | None = None,
                     log: Any = None) -> SimpleNamespace:
    """The `AppServices` fields the library and batch routes use."""
    return SimpleNamespace(db=db, provider=provider, webhook_secret=webhook_secret, log=log,
                           sync=LibrarySync(db, provider, log=log), batch_editor=BatchEditor(db))


def library_router(services: Any) -> Router:
    from primetime.library.batch_edit import add_batch_routes
    from primetime.library.library_routes import add_library_routes
    router = Router()
    api = router.group("api")
    add_library_routes(api, services)
    add_batch_routes(api, services)
    return router


def query_items(request: urllib.request.Request) -> list[tuple[str, str]]:
    """Swift `URLComponents(url:).queryItems` as (name, value) pairs."""
    return urllib.parse.parse_qsl(urllib.parse.urlsplit(request.full_url).query, keep_blank_values=True)


def url_path(request: urllib.request.Request) -> str:
    return urllib.parse.unquote(urllib.parse.urlsplit(request.full_url).path)


def result(status: int, data: str | bytes = b"", headers: dict[str, str] | None = None) -> HTTPResult:
    return HTTPResult(status=status, data=data.encode("utf-8") if isinstance(data, str) else data,
                      headers=headers or {})
