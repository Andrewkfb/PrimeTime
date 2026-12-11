"""Port of `Channels/ChannelRoutes.swift`: channel CRUD, logos, groups and renumbering, the guide (JSON and XMLTV),
now/next, playout status and the content picker.

`add_channel_routes(api, services)` uses `services.db`, `services.playout`, `services.config_directory`,
`services.database_path` and `services.logo_path(file)`.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from typing import Any

from primetime.channels.channel_lineup import add_channel_lineup_routes
from primetime.channels.channel_store import (
    ChannelDetail,
    ChannelDraft,
    ChannelStore,
    ChannelValidationError,
    RenumberChange,
)
from primetime.channels.guide_queries import GuideQueries
from primetime.channels.schedule_timeline import add_schedule_timeline_route
from primetime.channels.xmltv import XMLTV
from primetime.core.channels import (
    Airing,
    ChannelGroupInfo,
    ChannelList,
    ChannelSummary,
    FavoriteRequest,
    GuideChannel,
    GuideResponse,
    NowResponse,
    OrderMode,
    date_from_seconds,
)
from primetime.core.logos import GeneratedLogo, character_count, character_prefix, characters, is_letter, is_number
from primetime.database.sqlite import Database, Row, SQLiteError
from primetime.programming.channel_programming import ChannelProgramming, trim_whitespaces
from primetime.programming.playout_builder import AiringDraft, PlayoutBuilder
from primetime.programming.program_list import ChannelEntry, EntryKind, ProgramList, first_video_sql, like_escaped, \
    schedulable
from primetime.programming.seeded_random import daily_seed
from primetime.swiftjson import json_field
from primetime.util import iso_now, swift_int, trim_whitespace
from primetime.web import HTTPError, Request, Response


@dataclass
class AiringList:
    airings: list[Airing]
    randomSeed: str | None = None
    timeZone: str | None = None


@dataclass
class PreviewRequest:
    orderMode: OrderMode
    entries: list[ChannelEntry]
    id: int | None = None
    followCollectionOrder: bool | None = None
    programming: ChannelProgramming | None = None
    date: str | None = None


@dataclass
class GroupList:
    groups: list[ChannelGroupInfo]


@dataclass
class GroupRequest:
    name: str


@dataclass
class RenumberMove:
    """Swift `RenumberRequest.Move`."""

    channelID: int
    from_: int = json_field("from", required=True, default=0)
    to: int = json_field(required=True, default=0)


@dataclass
class RenumberRequest:
    Move = RenumberMove

    start: int
    step: int
    groupID: int | None = None
    #: Omitted or false previews the changes.
    apply: bool | None = None
    #: Browser confirmation applies only the moves shown in the last preview.
    expected: list[RenumberMove] | None = None


@dataclass
class RenumberResponse:
    changes: list[RenumberChange]
    applied: bool


@dataclass
class PlayoutInfo:
    horizonDays: int
    timeZone: str
    databasePath: str
    schemaVersion: int
    channels: int
    airings: int
    lastAiringEnd: datetime | None = None
    today: str | None = None


@dataclass
class PickerResult:
    kind: EntryKind
    refID: int
    title: str
    subtitle: str | None = None
    imageURL: str | None = None


@dataclass
class PickerPage:
    results: list[PickerResult]
    total: int
    offset: int


@dataclass
class FillerFolderList:
    folders: list[str]


@dataclass
class FillerClip:
    id: int
    title: str
    seconds: int


@dataclass
class FillerClipList:
    clips: list[FillerClip]


def channel_error(error: BaseException) -> BaseException:
    """Swift `channelError(_:)`: validation errors become 400s; everything else is rethrown unchanged."""
    if isinstance(error, ChannelValidationError):
        return HTTPError(HTTPStatus.BAD_REQUEST, error.description)
    return error


def _is_constraint(error: SQLiteError) -> bool:
    # Python reports extended result codes (2067 for UNIQUE); Swift compares the primary code.
    return error.code & 0xFF == 19


def _trunc_div(a: int, b: int) -> int:
    quotient = abs(a) // abs(b)
    return quotient if (a >= 0) == (b >= 0) else -quotient


def _parse_preview_date(selected: str, calendar: Any) -> int | None:
    """Swift's `DateFormatter` "yyyy-MM-dd" round trip in the playout calendar's zone: local midnight (or the first
    instant after a midnight DST gap), or None when the text doesn't format back the same."""
    if not ChannelProgramming.valid_date(selected):
        return None
    year, month, day = (int(part) for part in selected.split("-"))
    parsed = calendar.resolve(year, month, day)
    return parsed if ChannelProgramming.date_key(parsed, calendar) == selected else None


def add_channel_routes(api: Any, services: Any) -> None:
    """Swift `addChannelRoutes(_:services:)`."""
    add_schedule_timeline_route(api, services)
    add_channel_lineup_routes(api, services)
    db: Database = services.db
    store = ChannelStore(db)
    guide = GuideQueries(db)
    playout = services.playout

    def detail(id: int) -> ChannelDetail:  # noqa: A002 - Swift label
        result = store.detail(id, playout.today())
        if result is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return result

    def create_in_transaction(draft: ChannelDraft) -> int:
        def body() -> int:
            try:
                return store.create(draft, iso_now())
            except ChannelValidationError as error:
                raise channel_error(error) from None
        return db.transaction(body)

    # MARK: Channels

    def list_channels(_request: Request) -> ChannelList:
        return ChannelList(channels=store.summaries(), groups=store.groups())

    def create_channel(request: Request) -> ChannelDetail:
        draft = request.decode(ChannelDraft)
        id = create_in_transaction(draft)  # noqa: A001
        playout.rebuild(channel_id=id)
        return detail(id)

    def get_channel(request: Request) -> ChannelDetail:
        return detail(request.params.require_int("id"))

    def put_channel(request: Request) -> ChannelDetail:
        id = request.params.require_int("id")  # noqa: A001
        draft = request.decode(ChannelDraft)
        try:
            playout.save_channel(id, draft, iso_now())
        except ChannelValidationError as error:
            raise channel_error(error) from None
        return detail(id)

    def delete_channel(request: Request) -> Response:
        id = request.params.require_int("id")  # noqa: A001

        def body() -> None:
            previous = store.logo_file(id)
            if db.run("DELETE FROM channels WHERE id = ?", id) != 1:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            _artwork().remove(previous, "logos", services.config_directory, db)

        db.with_lock(body)
        return Response(HTTPStatus.NO_CONTENT)

    def duplicate_channel(request: Request) -> ChannelDetail:
        id = request.params.require_int("id")  # noqa: A001
        draft = store.draft(id)
        if draft is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        draft.name = character_prefix(draft.name + " (copy)", 80)
        draft.number = None
        copy_id = create_in_transaction(draft)
        playout.rebuild(channel_id=copy_id)
        return detail(copy_id)

    def put_favorite(request: Request) -> ChannelSummary:
        id = request.params.require_int("id")  # noqa: A001
        body = request.decode(FavoriteRequest)
        summary = store.summary(id) if store.set_favorite(id, body.favorite, iso_now()) else None
        if summary is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return summary

    def up_next(request: Request) -> AiringList:
        id = request.params.require_int("id")  # noqa: A001
        requested = request.query.get_int("count")
        count = min(50, max(1, requested if requested is not None else 10))
        channel = detail(id)
        airings = guide.upcoming(id, int(time.time()), count)
        return AiringList(airings=airings, randomSeed=channel.randomSeed, timeZone=playout.calendar.identifier)

    # What an unsaved draft would schedule, from where a save would rebuild.
    def preview(request: Request) -> AiringList:
        body = request.decode(PreviewRequest)
        date: int | None = None
        if body.date:
            date = _parse_preview_date(body.date, playout.calendar)
            if date is None:
                raise HTTPError(HTTPStatus.BAD_REQUEST, "Preview dates use YYYY-MM-DD.")
        programmed = body.programming is not None and body.programming.mode == ChannelProgramming.Mode.programmed
        try:
            drafts: list[AiringDraft] = playout.preview(
                body.id, body.orderMode, body.entries,
                follow=body.followCollectionOrder if body.followCollectionOrder is not None else True,
                programming=body.programming if body.programming is not None else ChannelProgramming(), date=date,
                count=30 if date is not None or programmed else 10)
        except ChannelValidationError as error:
            raise channel_error(error) from None
        day = playout.today()
        seed = (format(daily_seed(body.id, day), "x") if body.orderMode == OrderMode.random and body.id is not None
                else None)
        return AiringList(airings=guide.preview_airings(drafts, body.id if body.id is not None else 0),
                          randomSeed=seed, timeZone=playout.calendar.identifier)

    # MARK: Logos

    def get_logo(request: Request) -> Response:
        id = request.params.require_int("id")  # noqa: A001
        file = store.logo_file(id)
        data = _contents(services.logo_path(file)) if file is not None else None
        if file is not None and data is not None:
            # Uploaded SVGs are shown as images only; never let them run scripts.
            return Response(HTTPStatus.OK, [
                ("Content-Type", LogoUpload.content_type(file)), ("Cache-Control", "max-age=86400"),
                ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src data:"),
                ("Content-Length", str(len(data)))], data)
        channel = store.summary(id)
        if channel is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        svg = generated_logo(channel.number, channel.name).encode("utf-8")
        return Response(HTTPStatus.OK, [("Content-Type", "image/svg+xml"), ("Cache-Control", "max-age=300"),
                                        ("Content-Length", str(len(svg)))], svg)

    def put_logo(request: Request) -> ChannelSummary:
        id = request.params.require_int("id")  # noqa: A001
        if store.summary(id) is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        header = request.headers.get("Content-Type")
        parts = [part for part in header.split(";") if part] if header is not None else []
        kind = parts[0].lower() if parts else ""
        ext = LogoUpload.extensions.get(kind)
        if ext is None:
            raise HTTPError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Logos can be PNG, SVG, WebP or JPEG.")
        data = request.read_body(LogoUpload.max_bytes + 1)
        if len(data) > LogoUpload.max_bytes:
            raise HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Logos can be up to 2 MB.")
        if not data:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "The logo is empty.")

        def body() -> ChannelSummary:
            if store.summary(id) is None:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            _artwork().replace(data, f"{id}", ext, "logos", services.config_directory, db,
                               current=lambda: store.logo_file(id),
                               save=lambda file: store.set_logo_file(id, file, iso_now()))
            return store.summary(id)  # type: ignore[return-value]

        return db.with_lock(body)

    def delete_logo(request: Request) -> ChannelSummary:
        id = request.params.require_int("id")  # noqa: A001

        def body() -> ChannelSummary:
            previous = store.logo_file(id)
            store.set_logo_file(id, None, iso_now())
            summary = store.summary(id)
            if summary is None:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            _artwork().remove(previous, "logos", services.config_directory, db)
            return summary

        return db.with_lock(body)

    # MARK: Groups and renumbering

    def list_groups(_request: Request) -> GroupList:
        return GroupList(groups=store.groups())

    def create_group(request: Request) -> ChannelGroupInfo:
        body = request.decode(GroupRequest)
        try:
            return store.create_group(body.name)
        except ChannelValidationError as error:
            raise channel_error(error) from None

    def rename_group(request: Request) -> Response:
        id = request.params.require_int("id")  # noqa: A001
        name = trim_whitespaces(request.decode(GroupRequest).name)
        if not name or character_count(name) > 40:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "A group needs a name of up to 40 characters.")
        try:
            if db.run("UPDATE channel_groups SET name = ? WHERE id = ?", name, id) != 1:
                raise HTTPError(HTTPStatus.NOT_FOUND)
        except SQLiteError as error:
            if _is_constraint(error):
                raise HTTPError(HTTPStatus.CONFLICT, f"There's already a group called {name}.") from None
            raise
        return Response(HTTPStatus.NO_CONTENT)

    # Deleting a group keeps its channels.
    def delete_group(request: Request) -> Response:
        id = request.params.require_int("id")  # noqa: A001
        if db.run("DELETE FROM channel_groups WHERE id = ?", id) != 1:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return Response(HTTPStatus.NO_CONTENT)

    def renumber(request: Request) -> RenumberResponse:
        body = request.decode(RenumberRequest)
        if not (1 <= body.start <= ChannelStore.max_number) or body.step not in (1, 2, 5, 10):
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Start at 1–999 with a step of 1, 2, 5 or 10.")

        def transaction() -> RenumberResponse:
            changes = store.renumber_plan(body.groupID, body.start, body.step)
            moves = [RenumberMove(channelID=change.channelID, from_=change.from_, to=change.to) for change in changes]
            can_apply = (body.apply is True and bool(changes) and all(change.conflict is None for change in changes)
                         and (body.expected is None or body.expected == moves))
            if can_apply:
                store.apply_renumber(changes, iso_now())
            return RenumberResponse(changes=changes, applied=can_apply)

        return db.transaction(transaction)

    # MARK: Guide

    def build_guide(query: Any, from_: float, to: float, default_limit: int = 500) -> GuideResponse:
        """Shared by the JSON guide and the XMLTV export so they apply the same filters."""
        channels = store.summaries()
        group = swift_int(query.get("group"))
        if group is not None:
            channels = [channel for channel in channels if group in channel.groupIDs]
        if query.get("favorites") in ("1", "true"):
            channels = [channel for channel in channels if channel.favorite]
        numbers = query.get("numbers")
        if numbers is not None:
            bounds = [value for value in (swift_int(part) for part in numbers.split("-") if part) if value is not None]
            if len(bounds) == 2:
                low, high = bounds[0], max(bounds[0], bounds[1])
                channels = [channel for channel in channels if low <= channel.number <= high]
        total = len(channels)
        offset_value = swift_int(query.get("offset"))
        offset = max(0, offset_value if offset_value is not None else 0)
        limit_value = swift_int(query.get("limit"))
        limit = min(500, max(1, limit_value if limit_value is not None else default_limit))
        channels = channels[offset:][:limit]
        airings = guide.airings([channel.id for channel in channels], int(from_), int(to),
                                merged=query.get("raw") != "1")
        return GuideResponse(from_=date_from_seconds(from_), to=date_from_seconds(to), totalChannels=total,
                             channels=[GuideChannel(channel=channel, airings=airings.get(channel.id, []))
                                       for channel in channels])

    def get_guide(request: Request) -> GuideResponse:
        query = request.query
        from_ = _optional_time(query.get("from"))
        from_ = from_ if from_ is not None else time.time()
        to = _optional_time(query.get("to"))
        to = to if to is not None else from_ + 3 * 3600
        if not (to > from_ and to - from_ <= 7 * 86_400):
            raise HTTPError(HTTPStatus.BAD_REQUEST, "The guide window must be positive and at most 7 days.")
        response = build_guide(query, from_, to)
        if query.get("includeTimeZone") == "1":
            response.timeZone = playout.calendar.identifier
        return response

    # XMLTV guide export for other players. `days` (1-7, default 3), `from`, and the guide's
    # group/favorites/numbers filters apply. Guide data only: PrimeTime has no streams to link.
    def get_guide_xml(request: Request) -> Response:
        query = request.query
        from_ = _optional_time(query.get("from"))
        from_ = from_ if from_ is not None else time.time()
        days_value = swift_int(query.get("days"))
        days = days_value if days_value is not None else 3
        if not 1 <= days <= 7:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Days must be 1 to 7.")
        response = build_guide(query, from_, from_ + float(days) * 86_400)
        xml = XMLTV.render(response, request_base_url(request)).encode("utf-8")
        return Response(HTTPStatus.OK, [("Content-Type", "application/xml; charset=utf-8"),
                                        ("Cache-Control", "no-cache"), ("Content-Length", str(len(xml)))], xml)

    def get_now(request: Request) -> NowResponse:
        query = request.query
        channels = store.summaries()
        id = swift_int(query.get("id"))  # noqa: A001
        number = swift_int(query.get("channel"))
        if id is not None:
            channel = next((item for item in channels if item.id == id), None)
        elif number is not None:
            channel = next((item for item in channels if item.number == number), None)
        else:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Pass channel=<number> or id=<channel ID>.")
        if channel is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return guide.now(channel, time.time())

    def get_playout(_request: Request) -> PlayoutInfo:
        counts = db.query("SELECT COUNT(*) AS n, MAX(end) AS last FROM airings")
        row = counts[0] if counts else None
        channel_rows = db.query("SELECT COUNT(*) AS n FROM channels")
        channel_count = channel_rows[0].int("n") if channel_rows else None
        last = row.int("last") if row is not None else None
        airing_count = row.int("n") if row is not None else None
        return PlayoutInfo(
            horizonDays=_trunc_div(PlayoutBuilder.horizon, 86_400), timeZone=playout.calendar.identifier,
            databasePath=services.database_path, schemaVersion=db.schema_version,
            channels=channel_count if channel_count is not None else 0,
            airings=airing_count if airing_count is not None else 0,
            lastAiringEnd=date_from_seconds(last) if last is not None else None, today=playout.today())

    # MARK: Content picker

    def filler_folders(_request: Request) -> FillerFolderList:
        locations: dict[int, list[str]] = {}
        for row in db.query("SELECT id, locations FROM libraries"):
            locations[row.int("id")] = _string_list(row.string("locations"))  # type: ignore[index]
        rows = db.query(f"SELECT path, library_id FROM items WHERE path IS NOT NULL AND {schedulable()}")
        paths: set[str] = set()
        for row in rows:
            library_id = row.int("library_id")
            roots = locations.get(library_id if library_id is not None else -1, [])
            path = _deleting_last_path_component(row.string("path"))  # type: ignore[arg-type]
            while path != "/" and path:
                paths.add(path)
                if path in roots:
                    break
                parent = _deleting_last_path_component(path)
                if parent == path or not any(path.startswith(root + "/") for root in roots):
                    break
                path = parent
        return FillerFolderList(folders=sorted(paths, key=_swift_string_key))

    def filler_clips(request: Request) -> FillerClipList:
        folder = request.query.get("folder") or ""
        text = trim_whitespace(request.query.get("q") or "")
        prefix = folder + ("" if folder.endswith("/") else "/")
        rows = db.query(f"""
            SELECT id, title, runtime_ticks FROM items WHERE {ProgramList.playable()}
              AND (? = '' OR path LIKE ? ESCAPE '\\') AND (? = '' OR title LIKE ? ESCAPE '\\')
            ORDER BY path COLLATE NOCASE LIMIT 500
            """, folder, like_escaped(prefix) + "%", text, "%" + like_escaped(text) + "%")
        return FillerClipList(clips=[FillerClip(id=row.int("id"), title=row.string("title") or "",  # type: ignore[arg-type]
                                                seconds=_trunc_div(row.int64("runtime_ticks") or 0, 10_000_000))
                                     for row in rows])

    def library_search(request: Request) -> PickerPage:
        query = request.query
        kind = query.get("kind")
        if kind is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Unknown kind.")
        text = trim_whitespaces(query.get("q") or "")
        offset_value = swift_int(query.get("offset"))
        offset = max(0, offset_value if offset_value is not None else 0)
        limit_value = swift_int(query.get("limit"))
        limit = min(200, max(1, limit_value if limit_value is not None else 60))
        if kind == "collections":
            kinds = [EntryKind.primeCollection, EntryKind.collection]
        elif kind == "videoSources":
            kinds = [EntryKind.videoGroup, EntryKind.video] if character_count(text) >= 2 else [EntryKind.videoGroup]
        else:
            try:
                kinds = [EntryKind(kind)]
            except ValueError:
                raise HTTPError(HTTPStatus.BAD_REQUEST, "Unknown kind.") from None
        return picker_search(db, kinds, text, offset, limit)

    api.get("channels", list_channels)
    api.post("channels", create_channel)
    api.get("channels/:id", get_channel)
    api.put("channels/:id", put_channel)
    api.delete("channels/:id", delete_channel)
    api.post("channels/:id/duplicate", duplicate_channel)
    api.put("channels/:id/favorite", put_favorite)
    api.get("channels/:id/upnext", up_next)
    api.post("channels/preview", preview)
    api.get("channels/:id/logo", get_logo)
    api.put("channels/:id/logo", put_logo)
    api.delete("channels/:id/logo", delete_logo)
    api.get("channel-groups", list_groups)
    api.post("channel-groups", create_group)
    api.put("channel-groups/:id", rename_group)
    api.delete("channel-groups/:id", delete_group)
    api.post("channels/renumber", renumber)
    api.get("guide", get_guide)
    api.get("guide.xml", get_guide_xml)
    api.get("now", get_now)
    api.get("playout", get_playout)
    api.get("library/filler-folders", filler_folders)
    api.get("library/filler-clips", filler_clips)
    api.get("library/search", library_search)


# MARK: Helpers


_ISO8601 = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})")


def _iso8601(text: str, fractional: bool) -> float | None:
    """`ISO8601DateFormatter` with `.withInternetDateTime` (and `.withFractionalSeconds` when `fractional`)."""
    match = _ISO8601.fullmatch(text)
    if match is None or (match.group(7) is not None) != fractional:
        return None
    year, month, day, hour, minute, second = (int(match.group(index)) for index in range(1, 7))
    zone = match.group(8)
    if zone == "Z":
        offset = timedelta(0)
    else:
        digits = zone[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        if zone[0] == "-":
            offset = -offset
    try:
        moment = datetime(year, month, day, hour, minute, second, tzinfo=timezone(offset))
    except ValueError:
        return None
    result = moment.timestamp()
    if fractional:
        # Foundation keeps milliseconds.
        result += int(match.group(7)[1:4].ljust(3, "0")) / 1000
    return result


def _swift_double(text: str) -> float | None:
    try:
        from primetime.rules.swift_text import swift_double
        return swift_double(text)
    except ImportError:
        try:
            return float(text) if text.strip() == text and "_" not in text else None
        except ValueError:
            return None


def parse_time(text: str) -> float | None:
    """Swift `parseTime(_:)`: Unix seconds, or ISO 8601 with or without fractional seconds."""
    seconds = _swift_double(text)
    if seconds is not None:
        return seconds
    parsed = _iso8601(text, False)
    return parsed if parsed is not None else _iso8601(text, True)


def _optional_time(text: str | None) -> float | None:
    return parse_time(text) if text is not None else None


def _swift_string_key(value: str) -> str:
    """Swift `String` `<`: canonical equivalence, ordered by NFC code points."""
    return unicodedata.normalize("NFC", value)


def _deleting_last_path_component(path: str) -> str:
    """Foundation `NSString.deletingLastPathComponent`."""
    stripped = path.rstrip("/") if path != "/" else path
    if stripped == "":
        return "/" if path.startswith("/") else ""
    index = stripped.rfind("/")
    if index < 0:
        return ""
    if index == 0:
        return "/"
    return stripped[:index].rstrip("/") or "/"


def _string_list(text: str | None) -> list[str]:
    """`try? JSONDecoder().decode([String].self, ...)`, empty on any mismatch."""
    if text is None:
        return []
    try:
        value = json.loads(text)
    except ValueError:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return []
    return value


def _contents(path: str) -> bytes | None:
    """`FileManager.default.contents(atPath:)`."""
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


@dataclass
class _PickerQuery:
    fields: str
    matching: str
    order: str
    values: list[Any]
    decode: Callable[[Row], PickerResult]


def picker_search(db: Database, kinds: list[EntryKind], text: str, offset: int, limit: int) -> PickerPage:
    queries = [query for query in (picker_query(kind, text) for kind in kinds) if query is not None]

    def body() -> PickerPage:
        page = PickerPage(results=[], total=0, offset=offset)
        for query in queries:
            counted = db.query(f"SELECT COUNT(*) AS n {query.matching}", *query.values)
            count = (counted[0].int("n") if counted else None) or 0
            skip = max(0, offset - page.total)
            page.total += count
            remaining = limit - len(page.results)
            if skip < count and remaining > 0:
                rows = db.query(f"""
                    SELECT {query.fields} {query.matching}
                    ORDER BY {query.order} LIMIT ? OFFSET ?
                    """, *query.values, remaining, skip)
                page.results.extend(query.decode(row) for row in rows)
        return page

    return db.with_lock(body)


def picker_query(kind: EntryKind, text: str) -> _PickerQuery | None:
    pattern = "%" + like_escaped(text) + "%"
    if kind in (EntryKind.movie, EntryKind.series, EntryKind.video):
        show_episodes = ("SELECT COUNT(*) FROM items e WHERE e.series_id = i.id AND e.kind = 'episode' AND "
                         f"{schedulable('e')}")
        filter_sql = "i.missing = 0" if kind == EntryKind.series else schedulable("i")
        with_episodes = f"AND ({show_episodes}) > 0" if kind == EntryKind.series else ""

        def decode_item(row: Row) -> PickerResult:
            if kind == EntryKind.series:
                subtitle: str | None = f"{row.int('episodes') or 0} episodes"
            elif kind == EntryKind.video:
                subtitle = row.string("group_name")
            else:
                year = row.int("year")
                subtitle = str(year) if year is not None else None
            return PickerResult(kind=kind, refID=row.int("id"), title=row.string("title"),  # type: ignore[arg-type]
                                subtitle=subtitle, imageURL=f"/api/images/items/{row.int('id')}")

        return _PickerQuery(fields=f"""i.id, i.title, i.year, g.name AS group_name,
              ({show_episodes}) AS episodes""", matching=f"""
            FROM items i LEFT JOIN video_groups g ON g.id = i.video_group_id
            WHERE i.kind = ? AND {filter_sql} AND i.title LIKE ? ESCAPE '\\' {with_episodes}
            """, order="i.sort_title, i.id", values=[kind.value, pattern], decode=decode_item)
    if kind == EntryKind.episode:
        # Episode search starts at two characters; there can be thousands.
        if character_count(text) < 2:
            return None

        def decode_episode(row: Row) -> PickerResult:
            season, episode = row.int("season_number"), row.int("episode_number")
            code = (f"S{season}" if season is not None else "") + (f"E{episode}" if episode is not None else "")
            parts = [part for part in (row.string("series_title"), code if code else None) if part is not None]
            return PickerResult(kind=EntryKind.episode, refID=row.int("id"), title=row.string("title"),  # type: ignore[arg-type]
                                subtitle=" · ".join(parts), imageURL=f"/api/images/items/{row.int('id')}")

        return _PickerQuery(fields="e.id, e.title, e.season_number, e.episode_number, s.title AS series_title",
                            matching=f"""
            FROM items e
            LEFT JOIN items s ON s.id = e.series_id
            WHERE e.kind = 'episode' AND {schedulable('e')} AND (e.title LIKE ? ESCAPE '\\' OR s.title LIKE ? ESCAPE '\\')
            """, order="s.sort_title, e.season_number, e.episode_number, e.id", values=[pattern, pattern],
                            decode=decode_episode)
    if kind == EntryKind.videoGroup:
        videos = ("SELECT COUNT(*) FROM items v WHERE v.id IN (SELECT item_id FROM video_group_members WHERE "
                  f"group_id = g.id) AND {schedulable('v')}")

        def decode_group(row: Row) -> PickerResult:
            place = row.string("path")
            place = place if place is not None else (row.string("library_name") or "")
            first = row.int("first_video")
            return PickerResult(kind=EntryKind.videoGroup, refID=row.int("id"), title=row.string("name"),  # type: ignore[arg-type]
                                subtitle=f"{row.int('videos') or 0} videos · {place}",
                                imageURL=f"/api/images/items/{first}" if first is not None else None)

        return _PickerQuery(fields=f"""g.id, g.name, g.path, l.name AS library_name,
              ({videos}) AS videos,
              {first_video_sql()}""", matching=f"""
            FROM video_groups g JOIN libraries l ON l.id = g.library_id
            WHERE g.missing = 0 AND g.name LIKE ? ESCAPE '\\' AND ({videos}) > 0
            """, order="g.name COLLATE NOCASE, g.id", values=[pattern], decode=decode_group)
    if kind == EntryKind.collection:
        return _PickerQuery(
            fields="c.id, c.title, (SELECT COUNT(*) FROM provider_collection_items m WHERE m.collection_id = c.id) AS n",
            matching="FROM provider_collections c WHERE c.missing = 0 AND c.title LIKE ? ESCAPE '\\'",
            order="c.sort_title, c.id", values=[pattern],
            decode=lambda row: PickerResult(kind=EntryKind.collection, refID=row.int("id"),  # type: ignore[arg-type]
                                            title=row.string("title"),  # type: ignore[arg-type]
                                            subtitle=f"Jellyfin collection · {row.int('n') or 0} items",
                                            imageURL=None))
    if kind == EntryKind.primeCollection:
        def decode_collection(row: Row) -> PickerResult:
            parts = [part for part in ("PrimeTime collection", "Smart" if row.string("rule") is not None else None,
                                       "Plays in order" if row.string("playback") == "order" else None)
                     if part is not None]
            return PickerResult(kind=EntryKind.primeCollection, refID=row.int("id"),  # type: ignore[arg-type]
                                title=row.string("title"), subtitle=" · ".join(parts),  # type: ignore[arg-type]
                                imageURL=f"/api/collections/{row.int('id')}/image")

        return _PickerQuery(fields="id, title, rule, playback",
                            matching="FROM collections WHERE title LIKE ? ESCAPE '\\' OR sort_name LIKE ? ESCAPE '\\'",
                            order="COALESCE(sort_name, title) COLLATE NOCASE, id", values=[pattern, pattern],
                            decode=decode_collection)
    return None  # .rule


class LogoUpload:
    max_bytes = 2 * 1024 * 1024
    extensions = {"image/png": "png", "image/svg+xml": "svg", "image/webp": "webp", "image/jpeg": "jpg"}

    @staticmethod
    def content_type(file: str) -> str:
        return next((key for key, value in LogoUpload.extensions.items() if file.endswith("." + value)),
                    "application/octet-stream")


def generated_logo(number: int, name: str) -> str:
    """A square logo with the channel number and initials, for channels without one."""
    logo = GeneratedLogo.make(number, name)
    escaped = logo.initials.replace("&", "&amp;").replace("<", "&lt;")
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 500"><rect width="500" height="500" rx="90" '
            f'fill="{logo.color}"/><text x="250" y="235" font-family="-apple-system, Helvetica, Arial, sans-serif" '
            'font-size="190" font-weight="700" fill="#fff" text-anchor="middle">'
            f'{escaped}</text><text x="250" y="380" font-family="-apple-system, Helvetica, Arial, sans-serif" '
            'font-size="110" font-weight="600" fill="#fff" fill-opacity="0.85" text-anchor="middle">'
            f'{number}</text></svg>')


def request_base_url(request: Request) -> str | None:
    """`http(s)://host[:port]` as the client reached the server, for absolute artwork links in exports. Only a plain
    host[:port] is trusted from the Host header; anything else yields None (relative icons are dropped)."""
    host = request.headers.get("Host")
    if not host or not all(is_letter(character) or is_number(character) or character in ".-:[]"
                           for character in characters(host)):
        return None
    scheme = "https" if request.headers.get("X-Forwarded-Proto") == "https" else "http"
    return f"{scheme}://{host}"


# MARK: Artwork


def _artwork() -> Any:
    """`primetime.operations.artwork.Artwork` when that port exists, else the local copy below."""
    try:
        from primetime.operations.artwork import Artwork
        return Artwork
    except ImportError:
        return _LocalArtwork


class _LocalArtwork:
    """Port of `Operations/Artwork.swift` used until the operations port provides it. Managed artwork mutations share
    the backup lock. Delete only a safe, unreferenced file, after its database reference has changed successfully."""

    @staticmethod
    def replace(data: bytes, prefix: str, ext: str, folder: str, directory: str, db: Database,
                current: Callable[[], str | None], save: Callable[[str], None]) -> None:
        base = os.path.join(directory, folder)
        os.makedirs(base, exist_ok=True)
        file = f"{prefix}-{str(uuid.uuid4()).lower()}.{ext}"
        previous = current()
        path = os.path.join(base, file)
        temporary = path + ".tmp-" + uuid.uuid4().hex
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
        try:
            save(file)
        except BaseException:
            try:
                os.remove(path)
            except OSError:
                pass
            raise
        _LocalArtwork.remove(previous, folder, directory, db)

    @staticmethod
    def remove(file: str | None, folder: str, directory: str, db: Database) -> None:
        from primetime.operations.backup import Backups
        if file is None or not Backups.valid_path(f"{folder}/{file}"):
            return
        if folder not in ("logos", "images"):
            return
        reference = "channels WHERE logo_file" if folder == "logos" else "collections WHERE image_file"
        if db.query(f"SELECT id FROM {reference} = ? LIMIT 1", file):
            return
        base = os.path.join(directory, folder)
        if os.path.islink(base):
            return
        # Cleanup is best effort; a filesystem failure must not turn a successful mutation into a failed response.
        try:
            os.remove(os.path.join(base, file))
        except OSError:
            pass

