"""Port of `Providers/JellyfinClient.swift`: the Jellyfin implementation of `LibraryProvider`.

A transport takes a `urllib.request.Request` and returns an `HTTPResult`, raising on network failure. The default
transports use urllib without redirects, cookies, stored credentials or proxies; their failures are `URLError`s
(Swift `URLError`) with fixed messages, so no URL, key or path can leak through an error description. Tests inject
a stub transport.
"""
from __future__ import annotations

import errno
import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.providers.library_provider import (
    CollectionPublishingInfo,
    LibraryProvider,
    ProviderCollection,
    ProviderItem,
    ProviderItemKind,
    ProviderLibrary,
    ProviderLibraryScan,
    ProviderPerson,
    ProviderStream,
    ProviderUserData,
    ProviderUserDataChange,
    ProviderVideoFolder,
    RangeRead,
)
from primetime.providers.no_redirects import no_redirect_opener
from primetime.swiftjson import json_field
from primetime.sync.video_groups import deleting_path_extension, last_path_component
from primetime.util import swift_int

if TYPE_CHECKING:
    from primetime.configuration import JellyfinConfiguration
    from primetime.library.batch_edit import MetadataEdit
    from primetime.library.batch_undo import MetadataValues

__all__ = ["HTTPResult", "JellyfinClient", "JellyfinError", "JellyfinItem", "JellyfinItemPage", "Transport",
           "URLError", "network_transport"]


@dataclass
class HTTPResult:
    """Swift `HTTPResult`: what a transport returns for one request."""

    status: int
    data: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        return next((value for key, value in self.headers.items() if key.lower() == lowered), None)


#: Swift `JellyfinClient.Transport`: sends one request and returns its result, raising on network failure.
Transport = Callable[[urllib.request.Request], HTTPResult]


# MARK: Errors


class JellyfinError(Exception):
    """Swift `JellyfinError`: `invalid_response()`, `http_status(status)` or `rejected(status, endpoint,
    parameters)`. A rejection names the endpoint and (for HTTP 400) which parameters Jellyfin rejected; parameter
    names only, since Jellyfin echoes the offending values, which can include credentials or paths."""

    def __init__(self, kind: str, status: int | None = None, endpoint: str | None = None,
                 parameters: list[str] | None = None):
        super().__init__(kind)
        self.kind = kind
        self.status = status
        self.endpoint = endpoint
        self.parameters = parameters or []

    @classmethod
    def invalid_response(cls) -> JellyfinError:
        return cls("invalidResponse")

    @classmethod
    def http_status(cls, status: int) -> JellyfinError:
        return cls("httpStatus", status=status)

    @classmethod
    def rejected(cls, status: int, endpoint: str, parameters: list[str]) -> JellyfinError:
        return cls("rejected", status=status, endpoint=endpoint, parameters=parameters)

    @property
    def description(self) -> str:
        if self.kind == "invalidResponse":
            return "Jellyfin sent an invalid response."
        if self.kind == "httpStatus":
            return f"Jellyfin returned HTTP {self.status}."
        text = f"Jellyfin returned HTTP {self.status} for {self.endpoint}"
        if not self.parameters:
            return text + "."
        text += f" (rejected: {', '.join(self.parameters)})."
        if any(parameter.lower() == "userid" for parameter in self.parameters):
            text += " Check the Jellyfin user setting: it must be the user's ID, not their username."
        return text

    def __str__(self) -> str:
        return self.description


class URLError(OSError):
    """Swift `URLError`: a transport failure with a Foundation error code and a fixed message (never a URL)."""

    cancelled = -999
    unknown = -1
    bad_url = -1000
    timed_out = -1001
    unsupported_url = -1002
    cannot_find_host = -1003
    cannot_connect_to_host = -1004
    network_connection_lost = -1005
    not_connected_to_internet = -1009
    bad_server_response = -1011
    secure_connection_failed = -1200

    def __init__(self, code: int):
        super().__init__(f"URLError {code}")
        self.code = code

    def __str__(self) -> str:
        return f"The operation couldn't be completed. (NSURLErrorDomain error {self.code}.)"


def is_timeout(error: BaseException) -> bool:
    """A `URLError(.timedOut)`, or a raw `TimeoutError` from a custom transport."""
    if isinstance(error, URLError):
        return error.code == URLError.timed_out
    return isinstance(error, TimeoutError)


def _url_error(error: BaseException) -> URLError:
    """Maps a urllib/socket failure to a `URLError` code, like URLSession reports it.

    SWIFT-PARITY: URLSession distinguishes more failures than urllib exposes; anything not matched below is
    `unknown` (-1), so a sync error reads "network error -1." where Swift could name another code."""
    if isinstance(error, URLError):
        return error
    reason: Any = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, TimeoutError):
        return URLError(URLError.timed_out)
    if isinstance(reason, socket.gaierror):
        return URLError(URLError.cannot_find_host)
    if isinstance(reason, ConnectionRefusedError):
        return URLError(URLError.cannot_connect_to_host)
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                           http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return URLError(URLError.network_connection_lost)
    if isinstance(reason, ssl.SSLError):
        return URLError(URLError.secure_connection_failed)
    if isinstance(reason, http.client.HTTPException):
        return URLError(URLError.bad_server_response)
    if isinstance(reason, OSError) and reason.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
        return URLError(URLError.not_connected_to_internet)
    if isinstance(reason, ValueError):
        return URLError(URLError.unsupported_url)
    return URLError(URLError.unknown)


def network_transport(request_timeout: float = 10, resource_timeout: float = 30) -> Transport:
    """Swift `JellyfinClient.defaultTransport`: `request_timeout` bounds each network wait (connecting, each read),
    `resource_timeout` the whole exchange. No redirects, so credentials can't be forwarded; a 3xx comes back as its
    own status."""
    opener = no_redirect_opener()

    def transport(request: urllib.request.Request) -> HTTPResult:
        deadline = time.monotonic() + resource_timeout
        try:
            try:
                response = opener.open(request, timeout=request_timeout)
            except urllib.error.HTTPError as error:
                response = error  # Non-2xx statuses are results, not failures (Swift returns them).
            with response:
                chunks: list[bytes] = []
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                status = response.status if response.status is not None else getattr(response, "code", 0)
                headers = dict(response.headers.items()) if response.headers is not None else {}
                return HTTPResult(status=int(status), data=b"".join(chunks), headers=headers)
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise _url_error(error) from None

    return transport


# MARK: DTOs (only the fields PrimeTime uses)


@dataclass
class _Execution:
    endTimeUTC: str | None = json_field("EndTimeUtc", default=None)


@dataclass
class _ScheduledTask:
    key: str | None = json_field("Key", default=None)
    state: str | None = json_field("State", default=None)
    lastExecutionResult: _Execution | None = json_field("LastExecutionResult", default=None)


@dataclass
class _VirtualFolder:
    itemID: str = json_field("ItemId")
    name: str = json_field("Name")
    collectionType: str | None = json_field("CollectionType", default=None)
    locations: list[str] | None = json_field("Locations", default=None)


@dataclass
class _Stream:
    type: str = json_field("Type")
    codec: str | None = json_field("Codec", default=None)
    codecTag: str | None = json_field("CodecTag", default=None)
    profile: str | None = json_field("Profile", default=None)
    language: str | None = json_field("Language", default=None)
    title: str | None = json_field("Title", default=None)
    width: int | None = json_field("Width", default=None)
    height: int | None = json_field("Height", default=None)
    channels: int | None = json_field("Channels", default=None)
    channelLayout: str | None = json_field("ChannelLayout", default=None)
    bitRate: int | None = json_field("BitRate", default=None)
    isDefault: bool | None = json_field("IsDefault", default=None)
    isExternal: bool | None = json_field("IsExternal", default=None)


@dataclass
class _Source:
    size: int | None = json_field("Size", default=None)
    container: str | None = json_field("Container", default=None)


@dataclass
class _NameOnly:
    name: str | None = json_field("Name", default=None)


@dataclass
class _Person:
    name: str | None = json_field("Name", default=None)
    role: str | None = json_field("Role", default=None)
    type: str | None = json_field("Type", default=None)


@dataclass
class _UserData:
    played: bool | None = json_field("Played", default=None)
    isFavorite: bool | None = json_field("IsFavorite", default=None)
    playCount: int | None = json_field("PlayCount", default=None)
    playbackPositionTicks: int | None = json_field("PlaybackPositionTicks", default=None)
    lastPlayedDate: str | None = json_field("LastPlayedDate", default=None)


_WHITESPACES = "\t                　"


@dataclass
class JellyfinItem:
    """Swift `JellyfinItem`."""

    id: str = json_field("Id")
    #: Jellyfin can omit or null the name of an item it has not finished identifying.
    name: str | None = json_field("Name", default=None)
    type: str = json_field("Type", required=True, default="")
    sortName: str | None = json_field("SortName", default=None)
    path: str | None = json_field("Path", default=None)
    overview: str | None = json_field("Overview", default=None)
    productionYear: int | None = json_field("ProductionYear", default=None)
    premiereDate: str | None = json_field("PremiereDate", default=None)
    officialRating: str | None = json_field("OfficialRating", default=None)
    communityRating: float | None = json_field("CommunityRating", default=None)
    criticRating: float | None = json_field("CriticRating", default=None)
    seriesID: str | None = json_field("SeriesId", default=None)
    seasonID: str | None = json_field("SeasonId", default=None)
    indexNumber: int | None = json_field("IndexNumber", default=None)
    parentIndexNumber: int | None = json_field("ParentIndexNumber", default=None)
    runTimeTicks: int | None = json_field("RunTimeTicks", default=None)
    container: str | None = json_field("Container", default=None)
    mediaStreams: list[_Stream] | None = json_field("MediaStreams", default=None)
    mediaSources: list[_Source] | None = json_field("MediaSources", default=None)
    people: list[_Person] | None = json_field("People", default=None)
    genres: list[str] | None = json_field("Genres", default=None)
    tags: list[str] | None = json_field("Tags", default=None)
    studios: list[_NameOnly] | None = json_field("Studios", default=None)
    providerIDs: dict[str, str] | None = json_field("ProviderIds", default=None)
    imageTags: dict[str, str] | None = json_field("ImageTags", default=None)
    dateCreated: str | None = json_field("DateCreated", default=None)
    userData: _UserData | None = json_field("UserData", default=None)

    def _display_title(self, kind: ProviderItemKind) -> str:
        """The item's name, or a stand-in when Jellyfin has none: "Season 2", "Episode 5", the file name or
        "Untitled"."""
        if self.name is not None and self.name.strip(_WHITESPACES):
            return self.name
        if kind is ProviderItemKind.season and self.indexNumber is not None:
            return "Specials" if self.indexNumber == 0 else f"Season {self.indexNumber}"
        if kind is ProviderItemKind.episode and self.indexNumber is not None:
            return f"Episode {self.indexNumber}"
        if self.path is not None:
            file = deleting_path_extension(last_path_component(self.path))
            if file:
                return file
        return "Untitled"

    @property
    def provider_item(self) -> ProviderItem | None:
        kind = _KINDS.get(self.type)
        if kind is None:
            return None
        year = self.productionYear
        if year is not None and year > 9999:
            # Some NFO writers put a full date (20221026) in the year field.
            year = int(str(year)[:4])
        user = self.userData
        source = self.mediaSources[0] if self.mediaSources else None
        is_episode, is_season = kind is ProviderItemKind.episode, kind is ProviderItemKind.season
        return ProviderItem(
            id=self.id, kind=kind, title=self._display_title(kind), sort_title=self.sortName, path=self.path,
            overview=self.overview, year=year, premiere_date=self.premiereDate, official_rating=self.officialRating,
            community_rating=self.communityRating, critic_rating=self.criticRating,
            series_id=self.seriesID if is_episode or is_season else None,
            season_id=self.seasonID if is_episode else None,
            season_number=self.parentIndexNumber if is_episode else (self.indexNumber if is_season else None),
            episode_number=self.indexNumber if is_episode else None,
            runtime_ticks=self.runTimeTicks, file_size=source.size if source is not None else None,
            container=(source.container if source is not None else None) or self.container,
            streams=[ProviderStream(type=s.type, codec=s.codec, codecTag=s.codecTag, profile=s.profile,
                                    language=s.language, title=s.title, width=s.width, height=s.height,
                                    channels=s.channels, channelLayout=s.channelLayout, bitRate=s.bitRate,
                                    isDefault=s.isDefault or False)
                     for s in (self.mediaStreams or []) if s.isExternal is not True],
            people=[ProviderPerson(name=p.name, role=p.role, type=p.type if p.type is not None else "Unknown")
                    for p in (self.people or []) if p.name],
            genres=list(self.genres or []), tags=list(self.tags or []),
            studios=[s.name for s in (self.studios or []) if s.name is not None],
            provider_ids=dict(self.providerIDs or {}),
            image_tag=(self.imageTags or {}).get("Primary"), date_added=self.dateCreated,
            user_data=ProviderUserData(
                played=bool(user and user.played), favorite=bool(user and user.isFavorite),
                play_count=(user.playCount if user and user.playCount is not None else 0),
                position_ticks=(user.playbackPositionTicks if user and user.playbackPositionTicks is not None else 0),
                last_played=user.lastPlayedDate if user else None))


_KINDS = {"Movie": ProviderItemKind.movie, "Series": ProviderItemKind.series, "Season": ProviderItemKind.season,
          "Episode": ProviderItemKind.episode, "Video": ProviderItemKind.video, "MusicVideo": ProviderItemKind.video}


@dataclass
class JellyfinItemPage:
    items: list[JellyfinItem] = json_field("Items")
    totalRecordCount: int = json_field("TotalRecordCount")


@dataclass
class _PublicInfo:
    Version: str


@dataclass
class _PublicIdentity:
    Id: str
    Version: str


@dataclass
class _Created:
    Id: str


# MARK: Client


# Characters `URL.appendingPathComponent` leaves alone in a path, and `URLComponents.queryItems` in a query item
# (`+` is replaced by %2B afterwards; `&` and `=` are escaped so they cannot split an item).
_PATH_SAFE = "/!$&'()*+,;=:@-._~"
_QUERY_SAFE = "!$'()*+,;:@/?-._~"
_URL_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~:/?#[]@!$&'()*+,;=%")


class JellyfinClient(LibraryProvider):
    """Swift `JellyfinClient`."""

    #: Items per request when looking items up by ID (bounds the URL length).
    page_size = 200
    #: Items per page when reading a whole library. Each item carries people, streams and sources, which a
    #: NAS-hosted Jellyfin can take minutes to build for 200 items; a page that times out is retried at half the
    #: size, down to `minimum_library_page_size`.
    library_page_size = 50
    minimum_library_page_size = 5
    fields = ("Path,Genres,Tags,People,Overview,ProviderIds,MediaStreams,MediaSources,DateCreated,"
              "SortName,ParentId,OfficialRating,PremiereDate,Studios")

    def __init__(self, configuration: JellyfinConfiguration, transport: Transport | None = None):
        self.configuration = configuration
        self.transport: Transport = transport or self.default_transport()
        #: Paged `/Items` reads. A page with people and streams can take Jellyfin well over 10 seconds to build on
        #: a NAS, so these get their own longer timeouts; everything else stays short.
        self.library_transport: Transport = transport or self.default_transport(request_timeout=60,
                                                                                resource_timeout=180)

    @staticmethod
    def default_transport(request_timeout: float = 10, resource_timeout: float = 30) -> Transport:
        """The real network transport: short timeouts by default and no redirects, so credentials can't be
        forwarded."""
        return network_transport(request_timeout, resource_timeout)

    def __repr__(self) -> str:  # Never show the API key.
        return "JellyfinClient()"

    # MARK: Requests

    def _url(self, path: str, query: dict[str, str] | None = None) -> str:
        base = self.configuration.base_url
        url = (base if base.endswith("/") else base + "/") + urllib.parse.quote(path, safe=_PATH_SAFE)
        if not query:
            return url
        encoded = "&".join(urllib.parse.quote(key, safe=_QUERY_SAFE) + "=" + urllib.parse.quote(value, safe=_QUERY_SAFE)
                           for key, value in sorted(query.items()))
        # HTTP query parsers commonly interpret a literal plus as a space.
        return url + "?" + encoded.replace("+", "%2B")

    def _request(self, url: str, accept: str = "application/json", range: str | None = None,  # noqa: A002
                 method: str = "GET", body: bytes | None = None) -> urllib.request.Request:
        request = urllib.request.Request(url, data=body, method=method)
        # Jellyfin 12 rejects the legacy X-Emby-Token header with 401.
        request.add_header("Authorization", f'MediaBrowser Token="{self.configuration.api_key}"')
        request.add_header("Accept", accept)
        if range is not None:
            request.add_header("Range", range)
        return request

    def _get(self, cls: Any, path: str, query: dict[str, str] | None = None, library_read: bool = False) -> Any:
        transport = self.library_transport if library_read else self.transport
        result = transport(self._request(self._url(path, query)))
        if result.status != 200:
            raise JellyfinError.rejected(status=result.status, endpoint=path, parameters=(
                self.rejected_parameters(result.data) if result.status == 400 else []))
        return swiftjson.decode(cls, swiftjson.loads(result.data))

    @staticmethod
    def rejected_parameters(body: bytes) -> list[str]:
        """Parameter names from an ASP.NET validation response (`{"errors":{"userId":[...]}}`); never the values."""
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return []
        if not isinstance(parsed, dict) or not isinstance(parsed.get("errors"), dict):
            return []
        names = [key for key in parsed["errors"]
                 if len(key) <= 40 and all(ch.isalpha() or ch.isnumeric() or ch == "_" for ch in key)]
        return sorted(names)[:5]

    @property
    def _personal_user_id(self) -> str | None:
        return self.configuration.personal_user_id

    def _all_items(self, query: dict[str, str], fields: str | None = None) -> list[JellyfinItem]:
        """Fetches every page of an `/Items` query."""
        return [item for page in self._item_pages(query, fields) for item in page]

    def _item_pages(self, query: dict[str, str], fields: str | None = None) -> Iterator[list[JellyfinItem]]:
        """Swift `allItems`, one page at a time.

        PERFORMANCE: Swift collects every page first; a caller that converts each page as it arrives never holds the
        whole library twice (Jellyfin's form and PrimeTime's). The requests and their order are the same."""
        query = dict(query)
        user_id = self._personal_user_id
        if user_id is None:
            query.pop("userId", None)
        else:
            query["userId"] = user_id
        query["enableUserData"] = "false" if user_id is None else "true"
        query["fields"] = self.fields if fields is None else fields
        query["enableImageTypes"] = "Primary"
        query["imageTypeLimit"] = "1"
        limit = self.library_page_size
        count = 0
        while True:
            query["startIndex"] = str(count)
            query["limit"] = str(limit)
            try:
                page: JellyfinItemPage = self._get(JellyfinItemPage, "Items", query, library_read=True)
            except Exception as error:
                if is_timeout(error) and limit > self.minimum_library_page_size:
                    limit = max(self.minimum_library_page_size, limit // 2)
                    continue
                raise
            if user_id is None:
                for item in page.items:
                    item.userData = None
            count += len(page.items)
            yield page.items
            if not page.items or count >= page.totalRecordCount:
                return

    # MARK: LibraryProvider

    def library_scan(self) -> ProviderLibraryScan | None:
        try:
            tasks = self._get(list[_ScheduledTask], "ScheduledTasks")
        except Exception:  # noqa: BLE001 - Swift `try?`
            return None
        scan = next((task for task in tasks if task.key == "RefreshLibrary"), None)
        if scan is None:
            return None
        finished = scan.lastExecutionResult.endTimeUTC if scan.lastExecutionResult is not None else None
        if scan.state in ("Running", "Cancelling"):
            return ProviderLibraryScan(active=True, last_finished_at=finished)
        if scan.state == "Idle":
            return ProviderLibraryScan(active=False, last_finished_at=finished)
        return None

    def libraries(self) -> list[ProviderLibrary]:
        return [ProviderLibrary(id=folder.itemID, name=folder.name, kind=folder.collectionType,
                                locations=folder.locations or [])
                for folder in self._get(list[_VirtualFolder], "Library/VirtualFolders")]

    def items_in(self, library: ProviderLibrary) -> list[ProviderItem]:
        return list(self.iter_items_in(library))

    def iter_items_in(self, library: ProviderLibrary) -> Iterator[ProviderItem]:
        kind = library.kind
        if kind == "movies":
            types = "Movie"
        elif kind == "tvshows":
            types = "Series,Season,Episode"
        elif kind == "homevideos":
            types = "Video"
        elif kind == "musicvideos":
            types = "MusicVideo"
        elif kind is None or kind == "mixed":
            types = "Movie,Series,Season,Episode,Video"
        else:
            return
        for page in self._item_pages({"parentId": library.id, "recursive": "true", "includeItemTypes": types}):
            for item in page:
                converted = item.provider_item
                if converted is not None:
                    yield converted

    def items(self, ids: list[str]) -> list[ProviderItem]:
        result: list[ProviderItem] = []
        for start in range(0, len(ids), self.page_size):
            batch = ids[start:start + self.page_size]
            result.extend(converted for item in self._all_items({"ids": ",".join(batch)})
                          if (converted := item.provider_item) is not None)
        return result

    def user_data(self, ids: list[str]) -> list[ProviderUserDataChange]:
        if self._personal_user_id is None:
            return []
        result: list[ProviderUserDataChange] = []
        for start in range(0, len(ids), self.page_size):
            batch = ids[start:start + self.page_size]
            for item in self._all_items({"ids": ",".join(batch), "enableUserData": "true"}, fields=""):
                data = item.userData
                if data is None:
                    continue
                result.append(ProviderUserDataChange(id=item.id, user_data=ProviderUserData(
                    played=bool(data.played), favorite=bool(data.isFavorite),
                    play_count=data.playCount if data.playCount is not None else 0,
                    position_ticks=data.playbackPositionTicks if data.playbackPositionTicks is not None else 0,
                    last_played=data.lastPlayedDate)))
        return result

    def collections(self) -> list[ProviderCollection]:
        collections: list[ProviderCollection] = []
        for box_set in self._all_items({"recursive": "true", "includeItemTypes": "BoxSet"}):
            members = self._all_items({"parentId": box_set.id})
            collections.append(ProviderCollection(
                id=box_set.id, title=box_set.name if box_set.name is not None else "Untitled collection",
                sort_title=box_set.sortName, overview=box_set.overview,
                image_tag=(box_set.imageTags or {}).get("Primary"), item_ids=[member.id for member in members]))
        return collections

    def video_folders(self, library: ProviderLibrary) -> list[ProviderVideoFolder]:
        if not library.is_video_library:
            return []
        items = self._all_items({"parentId": library.id, "recursive": "true", "includeItemTypes": "Folder"})
        return [ProviderVideoFolder(id=item.id, path=item.path,
                                    favorite=bool(item.userData is not None and item.userData.isFavorite))
                for item in items if item.path is not None]

    def server_version(self) -> str:
        return self._get(_PublicInfo, "System/Info/Public").Version

    def read_bytes(self, item_id: str, byte_range: tuple[int, int]) -> RangeRead:
        target = self._url(f"Videos/{item_id}/stream.mp4", {"static": "true"})
        result = self.transport(self._request(target, accept="*/*", range=f"bytes={byte_range[0]}-{byte_range[1]}"))
        if result.status not in (206, 416):
            raise JellyfinError.http_status(result.status)
        # Content-Range: bytes 0-15/123456 (206) or bytes */123456 (416).
        total = None
        content_range = result.header("Content-Range")
        if content_range is not None:
            parts = [part for part in content_range.split("/") if part]
            if parts:
                total = swift_int(parts[-1])
        return RangeRead(data=result.data if result.status == 206 else b"", total_size=total)

    def tuner_source_request(self, item_id: str, method: str, range: str | None) -> urllib.request.Request:  # noqa: A002
        """The internal origin and API key are used only by the server-side static media transport."""
        target = self._url(f"Videos/{item_id}/stream", {"static": "true"})
        source = self._request(target, accept="*/*", range=range, method=method)
        source.add_header("Accept-Encoding", "identity")
        return source

    def image(self, item_id: str, tag: str | None, max_height: int) -> tuple[bytes, str] | None:
        query = {"maxHeight": str(max_height), "quality": "90"}
        if tag is not None:
            query["tag"] = tag
        result = self.transport(self._request(self._url(f"Items/{item_id}/Images/Primary", query), accept="image/*"))
        if result.status == 404:
            return None
        if result.status != 200:
            raise JellyfinError.http_status(result.status)
        return result.data, result.header("Content-Type") or "image/jpeg"

    def edit_item(self, item_id: str, edits: list[MetadataEdit]) -> None:
        """Fetches the full item, changes only the edited fields and posts it back, as Jellyfin's own editor does,
        so every field PrimeTime doesn't know about is kept."""
        self.edit_item_recorded(item_id, edits, None, lambda before, after: None)

    @property
    def _single_item_query(self) -> dict[str, str]:
        """Includes user data only for the selected personal account."""
        user_id = self._personal_user_id
        return {"userId": user_id} if user_id is not None else {"enableUserData": "false"}

    def _post_json(self, url: str, value: Any) -> urllib.request.Request:
        request = self._request(url, method="POST", body=swiftjson.encode_bytes(value))
        request.add_header("Content-Type", "application/json")
        return request

    def edit_item_recorded(self, item_id: str, edits: list[MetadataEdit], expected: MetadataValues | None,
                           record: Callable[[MetadataValues, MetadataValues], None]) -> None:
        from primetime.library.batch_edit import MetadataEdit
        from primetime.library.batch_undo import BatchUndoError
        fetched = self.transport(self._request(self._url(f"Items/{item_id}", self._single_item_query)))
        if fetched.status != 200:
            raise JellyfinError.http_status(fetched.status)
        item = swiftjson.loads(fetched.data)
        if not isinstance(item, dict):
            raise JellyfinError.invalid_response()
        keys = {edit.field.value for edit in edits}
        before = {key: value for key, value in MetadataEdit.metadata_values(item).items() if key in keys}
        if expected is not None and before != expected:
            raise BatchUndoError.conflict()
        MetadataEdit.apply_to_item(edits, item)
        after = {key: value for key, value in MetadataEdit.metadata_values(item).items() if key in before}
        record(before, after)
        result = self.transport(self._post_json(self._url(f"Items/{item_id}"), item))
        if result.status not in (200, 204):
            raise JellyfinError.http_status(result.status)

    def collection_publishing_info(self) -> CollectionPublishingInfo:
        from primetime.collections.collection_publishing import PublicationError
        info = self._get(_PublicIdentity, "System/Info/Public")
        # Conservative compatibility policy: only movie/series shelves on known server families.
        # Episode/video entries are reported, never silently converted into whole shows.
        parts = [part for part in info.Version.split(".") if part]
        major = swift_int(parts[0] if parts else "") or 0
        if major not in (10, 11, 12) or not info.Id:
            raise PublicationError("Collection publishing has not been verified for this Jellyfin release.")
        return CollectionPublishingInfo(server_id=info.Id, version=info.Version, supported_kinds={"movie", "series"})

    def mirror_collection(self, marker: str, remote_id: str | None, title: str, item_ids: list[str]) -> str:
        from primetime.collections.collection_publishing import PublicationError
        # A recoverable temporary name closes the create-response-loss window. Normal display names are clean; a
        # provider metadata marker proves ownership before any membership is changed.
        temporary_name = "PrimeTime pending " + marker
        key = "PrimeTimeCollection"
        sets = self._all_items({"recursive": "true", "includeItemTypes": "BoxSet"})
        owned = [s for s in sets if (s.providerIDs or {}).get(key) == marker or s.name == temporary_name]
        if len(owned) > 1:
            raise PublicationError("Multiple Jellyfin mirrors have this ownership marker. Resolve the duplicates "
                                   "before publishing.")
        if remote_id is not None:
            existing = next((s for s in sets if s.id == remote_id), None)
            if existing is not None and (existing.providerIDs or {}).get(key) != marker \
                    and existing.name != temporary_name:
                raise PublicationError("The saved Jellyfin collection is no longer owned by PrimeTime.")
        mirror_id = owned[0].id if owned else None
        if mirror_id is None:
            create = self._request(self._url("Collections", {"name": temporary_name, "isLocked": "true"}),
                                   method="POST")
            result = self.transport(create)
            if result.status != 200:
                raise JellyfinError.http_status(result.status)
            mirror_id = swiftjson.decode(_Created, swiftjson.loads(result.data)).Id
        if not mirror_id:
            raise JellyfinError.invalid_response()
        fetched = self.transport(self._request(self._url(f"Items/{mirror_id}", self._single_item_query)))
        if fetched.status != 200:
            raise JellyfinError.invalid_response()
        metadata = swiftjson.loads(fetched.data)
        if not isinstance(metadata, dict) or metadata.get("Type") != "BoxSet":
            raise JellyfinError.invalid_response()
        raw_ids = metadata.get("ProviderIds")
        identifiers: dict[str, str] = dict(raw_ids) if isinstance(raw_ids, dict) and all(
            isinstance(v, str) for v in raw_ids.values()) else {}
        name = metadata.get("Name") if isinstance(metadata.get("Name"), str) else None
        if identifiers.get(key) != marker and name != temporary_name:
            raise PublicationError("Jellyfin mirror ownership could not be verified.")
        needs_metadata = (identifiers.get(key) != marker or name != title + " · PrimeTime"
                          or metadata.get("IsLocked") is not True)
        identifiers[key] = marker
        metadata["ProviderIds"] = identifiers
        metadata["Name"] = title + " · PrimeTime"
        metadata["IsLocked"] = True
        if needs_metadata:
            updated = self.transport(self._post_json(self._url(f"Items/{mirror_id}"), metadata))
            if updated.status not in (200, 204):
                raise JellyfinError.http_status(updated.status)
        existing_ids = {item.id for item in self._all_items({"parentId": mirror_id})}
        desired = set(item_ids)
        # Add first; failed adds cannot erase the previous mirror. Batches bound URL length.
        for method, ids in (("POST", sorted(desired - existing_ids)), ("DELETE", sorted(existing_ids - desired))):
            for start in range(0, len(ids), 50):
                batch = ids[start:start + 50]
                change = self._request(self._url(f"Collections/{mirror_id}/Items", {"ids": ",".join(batch)}),
                                       method=method)
                result = self.transport(change)
                if result.status not in (200, 204):
                    raise JellyfinError.http_status(result.status)
        actual = {item.id for item in self._all_items({"parentId": mirror_id})}
        if actual != desired:
            raise PublicationError("Jellyfin mirror readback did not match. Retry publishing.")
        return mirror_id

    def web_url(self, item_id: str) -> str:
        """Swift `webURL(itemID:).absoluteString`."""
        base = self.configuration.base_url
        base = base if base.endswith("/") else base + "/"
        candidate = base + "web/#/details?id=" + item_id
        # SWIFT-PARITY: `URL(string:)` fails for characters a URL can't hold; Swift then returns the base URL.
        if not set(candidate) <= _URL_CHARS or candidate.count("#") > 1:
            return self.configuration.base_url
        return candidate
