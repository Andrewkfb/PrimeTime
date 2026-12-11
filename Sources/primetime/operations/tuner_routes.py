"""Port of `Operations/TunerRoutes.swift`: the private tuner router, served only on the Unix socket.

It has no admin middleware or publicly served paths. `open` is the source transport
(`TunerMediaTransport.open` in the server; tests inject a stub).
"""
from __future__ import annotations

import re
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from http import HTTPStatus
from typing import Any

from primetime.channels.channel_store import ChannelStore
from primetime.channels.guide_queries import GuideQueries
from primetime.core.channels import Airing
from primetime.web import Headers, HTTPError, Request, Response, Router


class TunerSourceAccess(StrEnum):
    """Whether the tuner can read an airing's source from Jellyfin."""

    unchecked = "unchecked"
    available = "available"
    missing = "missing"
    unavailable = "unavailable"


class TunerSourceResponse:
    """Swift `TunerSourceResponse`: an upstream status, headers and body; `cancel` releases an unread body."""

    def __init__(self, status: int, headers: Headers | dict[str, str] | Iterable[tuple[str, str]] | None = None,
                 body: bytes | Iterable[bytes] = b"", cancel: Callable[[], None] | None = None):
        self.status = int(status)
        if isinstance(headers, dict):
            headers = Headers(headers.items())
        elif not isinstance(headers, Headers):
            headers = Headers(headers or ())
        self.headers = headers
        self.body = body
        self.cancel: Callable[[], None] = cancel or (lambda: None)


#: Swift `(URLRequest) async throws -> TunerSourceResponse`.
SourceOpener = Callable[[urllib.request.Request], TunerSourceResponse]


@dataclass
class _TunerAiring:
    start: datetime
    end: datetime
    airingKind: str | None = None
    inPoint: float | None = None
    outPoint: float | None = None
    loop: bool | None = None
    sourcePath: str | None = None

    @classmethod
    def make(cls, airing: Airing, include_source: bool) -> _TunerAiring:
        return cls(start=airing.start, end=airing.end, airingKind=airing.airingKind, inPoint=airing.inPoint,
                   outPoint=airing.outPoint, loop=airing.loop,
                   sourcePath=(f"/v1/channels/{airing.channelID}/airings/{airing.id}/source"
                               if include_source and airing.itemID > 0 else None))


@dataclass
class _TunerNow:
    current: _TunerAiring | None = None
    next: _TunerAiring | None = None


@dataclass
class _TunerStatus:
    sourceAccess: TunerSourceAccess


_RANGE = re.compile(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)")
_COPIED = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _seconds(value: float | datetime) -> float:
    return value.timestamp() if isinstance(value, datetime) else float(value)


def make_tuner_router(services: Any, clock: Callable[[], float | datetime] = _default_clock,
                      open: SourceOpener | None = None) -> Router:  # noqa: A002 - Swift label
    """Swift `makeTunerRouter(services:clock:open:)`."""
    from primetime.providers.jellyfin_client import JellyfinClient
    from primetime.providers.tuner_media_transport import TunerMediaTransport

    opener: SourceOpener = open or TunerMediaTransport.open
    router = Router()
    channels = ChannelStore(services.db)
    guide = GuideQueries(services.db)
    provider = services.provider if isinstance(services.provider, JellyfinClient) else None
    db = services.db

    def now_route(request: Request) -> _TunerNow:
        channel_id = request.params.require_int("id")
        channel = channels.summary(channel_id)
        if channel is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        now = guide.now(channel, clock())
        return _TunerNow(current=None if now.current is None else _TunerAiring.make(now.current, True),
                         next=None if now.next is None else _TunerAiring.make(now.next, False))

    def source_status(_: Request) -> _TunerStatus:
        now = int(_seconds(clock()))
        rows = db.query("""
            SELECT i.provider_id, i.missing FROM airings a JOIN items i ON a.item_id = i.id
            WHERE a.start <= ? AND a.end > ? ORDER BY i.missing, a.channel_id LIMIT 1
            """, now, now)
        if not rows:
            return _TunerStatus(TunerSourceAccess.unchecked)
        source = rows[0]
        item_id = source.string("provider_id")
        if item_id is None or source.bool("missing") is True:
            return _TunerStatus(TunerSourceAccess.missing)
        if provider is None:
            return _TunerStatus(TunerSourceAccess.unavailable)
        try:
            upstream = opener(provider.tuner_source_request(item_id, "GET", "bytes=0-0"))
        except Exception:  # noqa: BLE001 - Swift `try?`
            return _TunerStatus(TunerSourceAccess.unavailable)
        try:
            if upstream.status == 206:
                return _TunerStatus(TunerSourceAccess.available)
            if upstream.status == 404:
                return _TunerStatus(TunerSourceAccess.missing)
            return _TunerStatus(TunerSourceAccess.unavailable)
        finally:
            upstream.cancel()

    def source(request: Request) -> Response:
        channel = request.params.require_int("id")
        airing = request.params.require_int("airing")
        now = int(_seconds(clock()))
        # FFmpeg can issue a second range read while the previous slice is winding down.
        rows = db.query("""
            SELECT i.provider_id FROM airings a JOIN items i ON a.item_id = i.id
            WHERE a.id = ? AND a.channel_id = ? AND a.start <= ? AND a.end > ? AND i.missing = 0
            """, airing, channel, now, now - 5)
        item_id = rows[0].string("provider_id") if rows else None
        if item_id is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        if provider is None:
            raise HTTPError(HTTPStatus.SERVICE_UNAVAILABLE)
        # HTTPFields' subscript combines repeated fields with ", ".
        values = request.headers.get_all("Range")
        range_header = ", ".join(values) if values else None
        if range_header is not None and (len(range_header.encode("utf-8")) > 60
                                         or _RANGE.fullmatch(range_header) is None):
            raise HTTPError(HTTPStatus.BAD_REQUEST)
        try:
            upstream = opener(provider.tuner_source_request(item_id, request.method, range_header))
        except Exception:  # noqa: BLE001 - never pass upstream details on
            raise HTTPError(HTTPStatus.BAD_GATEWAY) from None
        headers: list[tuple[str, str]] = [("Cache-Control", "no-store")]
        for name in _COPIED:
            value = upstream.headers.get(name)
            if value is not None:
                headers.append((name, value))
        status = upstream.status
        if (status == 200 and range_header is None) or (status == 206 and upstream.headers.get("Content-Range")
                                                        is not None):
            if request.method == "HEAD":
                upstream.cancel()
                return Response(status, headers)
            return Response(status, headers, upstream.body)
        upstream.cancel()
        if status == 416:
            headers = [(name, value) for name, value in headers if name not in ("Content-Type", "Content-Length")]
            headers.append(("Content-Length", "0"))
            return Response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, headers)
        if status == 404:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        raise HTTPError(HTTPStatus.BAD_GATEWAY)

    router.get("/v1/channels/:id/now", now_route)
    router.get("/v1/source-status", source_status)
    router.get("/v1/channels/:id/airings/:airing/source", source)
    router.head("/v1/channels/:id/airings/:airing/source", source)
    return router

