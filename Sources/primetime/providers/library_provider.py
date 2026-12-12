"""Port of `Providers/LibraryProvider.swift`: the backend-neutral library types and the `LibraryProvider` protocol.

Swift overloads `items(in:)` and `items(ids:)`; here they are `items_in(library)` and `items(ids)`. Swift's
`ClosedRange<Int64>` is an inclusive `(lower, upper)` tuple, and `webURL(itemID:)` returns the URL as a string (its
`absoluteString`).
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from primetime import swiftjson

if TYPE_CHECKING:
    from primetime.library.batch_edit import MetadataEdit
    from primetime.library.batch_undo import MetadataValues


@dataclass
class ProviderLibrary:
    """A library as the provider reports it, with the folders it scans."""

    id: str
    name: str
    #: Provider collection type: movies, tvshows, homevideos, musicvideos or None for mixed.
    kind: str | None
    locations: list[str] = field(default_factory=list)

    @property
    def media_library(self) -> Any:
        """Swift `mediaLibrary`: the PrimeTimeCore `MediaLibrary` (id, name, kind)."""
        from primetime.core.library import MediaLibrary
        return MediaLibrary(id=self.id, name=self.name, kind=self.kind)

    @property
    def is_video_library(self) -> bool:
        """Libraries whose top-level folders become video groups."""
        return self.kind == "homevideos" or self.kind == "musicvideos"


class ProviderItemKind(StrEnum):
    movie = "movie"
    series = "series"
    season = "season"
    episode = "episode"
    video = "video"


@dataclass(kw_only=True, slots=True)
class ProviderStream:
    type: str
    codec: str | None = None
    #: Container codec tag, e.g. hvc1 or hev1 for HEVC.
    codecTag: str | None = None
    profile: str | None = None
    language: str | None = None
    title: str | None = None
    width: int | None = None
    height: int | None = None
    channels: int | None = None
    channelLayout: str | None = None
    bitRate: int | None = None
    isDefault: bool = swiftjson.json_field(required=True, default=False)


@dataclass(kw_only=True, slots=True)
class ProviderPerson:
    name: str
    role: str | None = None
    type: str


@dataclass(kw_only=True, slots=True)
class ProviderUserData:
    played: bool = False
    favorite: bool = False
    play_count: int = 0
    position_ticks: int = 0
    last_played: str | None = None


@dataclass
class ProviderUserDataChange:
    """A targeted user-state response, including folders that are not playable library items."""

    id: str
    user_data: ProviderUserData


@dataclass(kw_only=True, slots=True)
class ProviderItem:
    """One library item in backend-neutral form. Every item carries both the provider ID and the path."""

    id: str
    kind: ProviderItemKind
    title: str
    sort_title: str | None = None
    path: str | None = None
    overview: str | None = None
    year: int | None = None
    premiere_date: str | None = None
    official_rating: str | None = None
    community_rating: float | None = None
    critic_rating: float | None = None
    #: Provider IDs of the parent series and season (episodes, seasons).
    series_id: str | None = None
    season_id: str | None = None
    season_number: int | None = None
    episode_number: int | None = None
    runtime_ticks: int | None = None
    file_size: int | None = None
    container: str | None = None
    streams: list[ProviderStream] = field(default_factory=list)
    people: list[ProviderPerson] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    studios: list[str] = field(default_factory=list)
    provider_ids: dict[str, str] = field(default_factory=dict)
    image_tag: str | None = None
    date_added: str | None = None
    user_data: ProviderUserData = field(default_factory=ProviderUserData)

    @property
    def metadata_values(self) -> MetadataValues:
        """Swift `metadataValues` (Library/BatchUndo.swift)."""
        return {"genres": list(self.genres), "tags": list(self.tags), "studios": list(self.studios),
                "officialRating": [self.official_rating] if self.official_rating is not None else []}


@dataclass
class ProviderCollection:
    id: str
    title: str
    sort_title: str | None = None
    overview: str | None = None
    image_tag: str | None = None
    #: Provider IDs of the collection's members, in the provider's order.
    item_ids: list[str] = field(default_factory=list)


@dataclass
class ProviderLibraryScan:
    active: bool
    last_finished_at: str | None = None


@dataclass
class ProviderVideoFolder:
    id: str
    path: str
    favorite: bool


@dataclass
class RangeRead:
    data: bytes
    #: Total file size from `Content-Range`, if the server sent one.
    total_size: int | None = None


@dataclass
class CollectionPublishingInfo:
    server_id: str
    version: str
    supported_kinds: set[str]


def _publication_unavailable() -> Exception:
    from primetime.collections.collection_publishing import PublicationError
    return PublicationError("Collection publishing is unavailable for this provider.")


class LibraryProvider:
    """Backend-neutral library access (Swift protocol `LibraryProvider`). Jellyfin is the only implementation.

    Subclasses implement the abstract methods; the others have the protocol extension's defaults."""

    def library_scan(self) -> ProviderLibraryScan | None:
        """None when the provider does not expose a library scan status."""
        return None

    def libraries(self) -> list[ProviderLibrary]:
        raise NotImplementedError

    def items_in(self, library: ProviderLibrary) -> list[ProviderItem]:
        """Swift `items(in:)`: all playable items and their containers (series, seasons) in one library."""
        raise NotImplementedError

    def iter_items_in(self, library: ProviderLibrary) -> Iterator[ProviderItem]:
        """`items_in`, item by item. Python only: a provider that reads in pages yields each page as it arrives, so a
        caller that keeps a compact form of each item never holds the whole library as `ProviderItem`s."""
        yield from self.items_in(library)

    def items(self, ids: list[str]) -> list[ProviderItem]:
        """Swift `items(ids:)`: items by provider ID, for incremental updates."""
        raise NotImplementedError

    def user_data(self, ids: list[str]) -> list[ProviderUserDataChange]:
        return [ProviderUserDataChange(id=item.id, user_data=item.user_data) for item in self.items(ids)]

    def collections(self) -> list[ProviderCollection]:
        raise NotImplementedError

    def collection_publishing_info(self) -> CollectionPublishingInfo:
        raise _publication_unavailable()

    def mirror_collection(self, marker: str, remote_id: str | None, title: str, item_ids: list[str]) -> str:
        raise _publication_unavailable()

    def video_folders(self, library: ProviderLibrary) -> list[ProviderVideoFolder]:
        """The backing Jellyfin folders for PrimeTime's path-derived video groups."""
        raise NotImplementedError

    def read_bytes(self, item_id: str, byte_range: tuple[int, int]) -> RangeRead:
        """Reads the inclusive `byte_range` of the item's file through the direct-play endpoint."""
        raise NotImplementedError

    def image(self, item_id: str, tag: str | None, max_height: int) -> tuple[bytes, str] | None:
        """`(data, content_type)`, or None when the item has no image."""
        raise NotImplementedError

    def web_url(self, item_id: str) -> str:
        """A link that opens the item in the provider's own UI, for metadata editing."""
        raise NotImplementedError

    def edit_item(self, item_id: str, edits: list[MetadataEdit]) -> None:
        """Changes an item's genres, tags, studios or content rating in the provider (Batch Edit)."""
        raise NotImplementedError

    def edit_item_recorded(self, item_id: str, edits: list[MetadataEdit], expected: MetadataValues | None,
                           record: Callable[[MetadataValues, MetadataValues], None]) -> None:
        """The protocol extension in `Library/BatchUndo.swift`: reads the item, checks `expected`, records the
        before/after values, then edits."""
        from primetime.library.batch_undo import BatchUndoError
        from primetime.providers.jellyfin_client import JellyfinError
        found = self.items([item_id])
        if not found:
            raise JellyfinError.invalid_response()
        keys = {edit.field.value for edit in edits}
        before = {key: value for key, value in found[0].metadata_values.items() if key in keys}
        if expected is not None and before != expected:
            raise BatchUndoError.conflict()
        after = {key: list(value) for key, value in before.items()}
        for edit in edits:
            after[edit.field.value] = edit.apply(after.get(edit.field.value, []))
        record(before, after)
        self.edit_item(item_id, edits)
