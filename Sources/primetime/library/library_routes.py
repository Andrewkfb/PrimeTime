"""Port of `Library/LibraryRoutes.swift`: the library browser, sync controls, poster proxy and Jellyfin webhook."""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.library.library_queries import (
    ItemDetail,
    LibraryOverview,
    LibraryPage,
    LibraryQueries,
    LibraryTab,
    VideoGroupDetail,
)
from primetime.providers.jellyfin_client import JellyfinError, URLError
from primetime.sync.library_sync import SyncStatus
from primetime.sync.video_groups import natural_key
from primetime.web import HTTPError, Response

if TYPE_CHECKING:
    from primetime.web import Request, RouterGroup


class ConnectionFailure(StrEnum):
    """Swift `ConnectionTest.Failure`."""

    credentials = "credentials"
    unreachable = "unreachable"


@dataclass
class ConnectionTest:
    ok: bool
    libraries: list[Any]
    message: str | None = None
    failure: ConnectionFailure | None = None


@dataclass
class WebhookEvent:
    notificationType: str | None = swiftjson.json_field("NotificationType", default=None)
    itemID: str | None = swiftjson.json_field("ItemId", default=None)


@dataclass
class WebhookAccepted:
    accepted: int


_WEBHOOK_LIMIT = 256 * 1024


def normalized_item_id(item_id: str) -> str:
    """Jellyfin IDs appear with or without dashes; the cache stores the 32-character form."""
    return "".join(ch for ch in item_id.lower() if ch != "-" and not ch.isspace())


def constant_time_equal(lhs: str, rhs: str) -> bool:
    return hmac.compare_digest(lhs.encode("utf-8", "surrogatepass"), rhs.encode("utf-8", "surrogatepass"))


def add_library_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addLibraryRoutes`. Uses `services.db`, `services.provider`, `services.sync` and
    `services.webhook_secret`."""
    from primetime.app import require_provider, upstream

    queries = LibraryQueries(services.db)
    provider = services.provider

    def overview(_: Request) -> LibraryOverview:
        return LibraryOverview(configured=provider is not None, webhookEnabled=services.webhook_secret is not None,
                               sync=services.sync.status, counts=queries.counts(), libraries=queries.libraries(),
                               genres=queries.genres())

    def test(_: Request) -> ConnectionTest:
        connected = require_provider(provider)
        try:
            libraries = connected.libraries()
            return ConnectionTest(ok=True, libraries=[library.media_library for library in libraries])
        except JellyfinError as error:
            if error.kind == "rejected" and error.status in (401, 403):
                return ConnectionTest(ok=False, libraries=[], message="Jellyfin rejected PrimeTime's API key. "
                                      "Check the key or reconnect.", failure=ConnectionFailure.credentials)
            return ConnectionTest(ok=False, libraries=[], message=f"Jellyfin connection failed: {error.description}")
        except URLError:
            return ConnectionTest(ok=False, libraries=[], message="PrimeTime couldn't reach Jellyfin. Check that it "
                                  "is running and the address is correct.", failure=ConnectionFailure.unreachable)
        except Exception:  # noqa: BLE001
            return ConnectionTest(ok=False, libraries=[],
                                  message="Jellyfin connection failed. Check its address, API key and availability.")

    def sync_status(_: Request) -> SyncStatus:
        return services.sync.status

    def start_sync(_: Request) -> Response:
        require_provider(provider)
        if not services.sync.start_full("manual"):
            raise HTTPError(HTTPStatus.CONFLICT, "A sync is already running.")
        return Response(HTTPStatus.ACCEPTED)

    # Re-probes every non-faststart file and refreshes stream info.
    def recheck(_: Request) -> Response:
        require_provider(provider)
        if not services.sync.start_full("recheck", recheck=True):
            raise HTTPError(HTTPStatus.CONFLICT, "A sync is already running.")
        return Response(HTTPStatus.ACCEPTED)

    def items(request: Request) -> LibraryPage:
        query = request.query
        raw_tab = query.get("tab")
        try:
            tab = LibraryTab("movies" if raw_tab is None else raw_tab)
        except ValueError:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Unknown tab.") from None
        offset = max(0, query.get_int("offset") or 0)
        requested = query.get_int("limit")
        limit = min(500, max(1, 200 if requested is None else requested))
        return queries.page(tab=tab, search=query.get("q"), genre=query.get("genre"), sort=query.get("sort"),
                            offset=offset, limit=limit)

    def channels() -> Any:
        """Swift builds `ChannelStore(db:)` here; it is a stateless view of the database, so it is made on use."""
        from primetime.channels.channel_store import ChannelStore
        return ChannelStore(services.db)

    def item(request: Request) -> ItemDetail:
        item_id = request.params.get_int("id")
        detail = queries.item(item_id, provider) if item_id is not None else None
        if detail is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        from primetime.programming.program_list import EntryKind
        # Channels using the item directly, through its show or through its video group.
        try:
            kind = EntryKind(detail.entry.kind)
        except ValueError:
            kind = None
        store = channels()
        used_by: list[str] = store.channels_using(kind, item_id) if kind is not None else []
        if detail.seriesID is not None:
            used_by += store.channels_using(EntryKind.series, detail.seriesID)
        for row in services.db.query("SELECT group_id FROM video_group_members WHERE item_id = ?", item_id):
            group = row.int("group_id")
            if group is not None:
                used_by += store.channels_using(EntryKind.videoGroup, group)
        detail.usedBy = sorted(set(used_by), key=natural_key)
        return detail

    def group(request: Request) -> VideoGroupDetail:
        group_id = request.params.get_int("id")
        detail = queries.video_group(group_id) if group_id is not None else None
        if detail is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        from primetime.programming.program_list import EntryKind
        detail.usedBy = channels().channels_using(EntryKind.videoGroup, group_id)
        return detail

    # Posters are proxied so the browser never needs Jellyfin's address or key.
    def image(request: Request) -> Response:
        connected = require_provider(provider)
        item_id = request.params.get_int("id")
        source = queries.image_source(item_id) if item_id is not None else None
        if source is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        provider_id, tag = source
        requested = request.query.get_int("h")
        height = min(1080, max(60, 360 if requested is None else requested))
        found = upstream(lambda: connected.image(provider_id, tag, height))
        if found is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        data, content_type = found
        # The tag changes when the artwork does, so a tagged image can be cached for long.
        return Response(HTTPStatus.OK, [("Content-Type", content_type),
                                        ("Cache-Control", "max-age=300" if tag is None else "max-age=604800"),
                                        ("Content-Length", str(len(data)))], data)

    # Jellyfin Webhook plugin: Generic destination, a request header X-PrimeTime-Secret, and the template
    # {"NotificationType":"{{NotificationType}}","ItemId":"{{ItemId}}"}.
    def webhook(request: Request) -> WebhookAccepted:
        secret = services.webhook_secret
        if secret is None:
            raise HTTPError(HTTPStatus.NOT_FOUND, "The Jellyfin webhook is disabled. Set PRIMETIME_WEBHOOK_SECRET.")
        sent = request.headers.get("x-primetime-secret")
        if sent is None or not constant_time_equal(sent, secret):
            raise HTTPError(HTTPStatus.UNAUTHORIZED)
        data = request.read_body(_WEBHOOK_LIMIT)
        events: list[WebhookEvent]
        try:
            parsed = swiftjson.loads(data)
        except swiftjson.DecodeError:
            parsed = None
        try:
            events = swiftjson.decode(list[WebhookEvent], parsed)
        except swiftjson.DecodeError:
            try:
                events = [swiftjson.decode(WebhookEvent, parsed)]
            except swiftjson.DecodeError:
                events = []
        changed: list[str] = []
        removed: list[str] = []
        user_data: list[str] = []
        for event in events:
            if event.itemID is None:
                continue
            event_id = normalized_item_id(event.itemID)
            if not event_id:
                continue
            if event.notificationType == "ItemDeleted":
                removed.append(event_id)
            elif event.notificationType == "UserDataSaved":
                user_data.append(event_id)
            else:
                changed.append(event_id)
        if changed or removed:
            services.sync.enqueue_changes(changed=changed, removed=removed)
        if user_data:
            services.sync.enqueue_changes(changed=user_data, removed=[], user_data_only=True)
        return WebhookAccepted(accepted=len(changed) + len(removed) + len(user_data))

    api.get("library", overview)
    api.get("library/test", test)
    api.get("library/sync", sync_status)
    api.post("library/sync", start_sync)
    api.post("library/recheck", recheck)
    api.get("library/items", items)
    api.get("library/items/:id", item)
    api.get("library/groups/:id", group)
    api.get("images/items/:id", image)
    api.post("hooks/jellyfin", webhook)
