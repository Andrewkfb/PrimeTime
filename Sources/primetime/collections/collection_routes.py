"""Port of `Collections/CollectionRoutes.swift`."""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Any, TypeVar

from primetime.collections.collection_store import (
    CollectionDetail,
    CollectionDraft,
    CollectionEntry,
    CollectionItemInfo,
    CollectionStore,
    CollectionSummary,
    UsedByChannel,
)
from primetime.rules.rule_engine import RuleIndex
from primetime.rules.smart_rule import RuleItemType
from primetime.rules.swift_text import prefix
from primetime.util import iso_now
from primetime.web import HTTPError, Request, Response, RouterGroup

T = TypeVar("T")


@dataclass
class JellyfinCollectionInfo:
    id: int
    title: str
    count: int
    providerID: str
    importedCollectionID: int | None


@dataclass
class CollectionList:
    collections: list[CollectionSummary]
    jellyfin: list[JellyfinCollectionInfo]


@dataclass
class JellyfinCollectionDetail:
    id: int
    title: str
    webURL: str | None
    items: list[CollectionItemInfo]
    usedBy: list[UsedByChannel]


@dataclass
class CollectionDeleted:
    channels: list[int]


@dataclass
class JellyfinImportRequest:
    ids: list[int]


class JellyfinImportStatus(StrEnum):
    """Swift `JellyfinImportResult.Status`."""

    imported = "imported"
    skipped = "skipped"
    failed = "failed"


@dataclass
class JellyfinImportResult:
    Status = JellyfinImportStatus

    jellyfinID: int
    status: JellyfinImportStatus
    collectionID: int | None = None
    message: str | None = None


@dataclass
class JellyfinImportResponse:
    results: list[JellyfinImportResult]


@dataclass
class CollectionPreviewRequest:
    """Collection previews for drafts: an unsaved new collection (no ID) or edits to a saved one."""

    draft: CollectionDraft
    id: int | None = None

    def to_json(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if self.id is not None:
            result["id"] = self.id
        result["draft"] = self.draft
        return result


@dataclass
class ChannelFromCollection:
    kind: program_list.EntryKind


def collection_error(body: Callable[[], T]) -> T:
    """Validation errors as 400s with their message (Swift `collectionError`, which applies `channelError`)."""
    from primetime.channels.channel_store import ChannelValidationError

    try:
        return body()
    except ChannelValidationError as error:
        raise HTTPError(HTTPStatus.BAD_REQUEST, _description(error)) from None


def add_collection_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addCollectionRoutes(_:services:)`. Uses `services.db`, `services.playout`, `services.publisher`,
    `services.provider`, `services.config_directory` and `services.image_path(file)`."""
    from primetime.channels.channel_store import ChannelDraft, ChannelStore
    from primetime.core.channels import OrderMode

    db = services.db
    store = CollectionStore(db)
    channels = ChannelStore(db)
    playout = services.playout
    pcollection = program_list.EntryKind("pcollection")

    def detail(collection_id: int) -> CollectionDetail:
        result = store.detail(collection_id, RuleIndex.load(db))
        if result is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return result

    def rebuild_users(collection_id: int) -> None:
        """Channels that use the collection get a new playout from the end of their current airing."""
        ids = [channel.id for channel in store.used_by(pcollection, collection_id)]
        if ids:
            playout.rebuild(channel_ids=ids)

    def jellyfin_snapshot(collection_id: int, title: str, available_only: bool) -> CollectionDraft:
        draft = CollectionDraft(title=title)
        draft.ruleTypes = [RuleItemType.movie]
        entries = []
        for member in db.query("""\
SELECT i.id, i.kind FROM provider_collection_items c JOIN items i ON i.id = c.item_id
WHERE c.collection_id = ? AND (? = 0 OR i.missing = 0) ORDER BY c.position""", collection_id, available_only):
            try:
                kind = program_list.EntryKind(member.string("kind") or "")
            except ValueError:
                continue
            entries.append(CollectionEntry(kind=kind, refID=member.int("id")))
        draft.entries = entries
        return draft

    def list_collections(_: Request) -> CollectionList:
        jellyfin = [JellyfinCollectionInfo(id=row.int("id"), title=row.string("title"), count=row.int("n") or 0,
                                           providerID=row.string("provider_id") or "",
                                           importedCollectionID=row.int("imported_id"))
                    for row in db.query("""\
SELECT c.id, c.title, c.provider_id, imported.id AS imported_id,
       (SELECT COUNT(*) FROM provider_collection_items m WHERE m.collection_id = c.id) AS n
FROM provider_collections c LEFT JOIN collections imported ON imported.jellyfin_import_id = c.provider_id
WHERE c.missing = 0 ORDER BY c.sort_title, c.id""")]
        return CollectionList(collections=store.summaries(RuleIndex.load(db)), jellyfin=jellyfin)

    def create(request: Request) -> CollectionDetail:
        draft = request.decode(CollectionDraft)
        collection_id = collection_error(lambda: db.transaction(lambda: store.create(draft, iso_now())))
        return detail(collection_id)

    def preview(request: Request) -> CollectionDetail:
        body = request.decode(CollectionPreviewRequest)
        image = store.image_file(body.id) if body.id is not None else None
        return store.detail_for_draft(body.id if body.id is not None else 0, body.draft, RuleIndex.load(db), image, "")

    def get_collection(request: Request) -> CollectionDetail:
        return detail(request.params.require_int("id"))

    def put_collection(request: Request) -> CollectionDetail:
        collection_id = request.params.require_int("id")
        draft = request.decode(CollectionDraft)
        collection_error(lambda: db.transaction(lambda: store.update(collection_id, draft, iso_now())))
        rebuild_users(collection_id)
        services.publisher.refresh(collection_id)
        return detail(collection_id)

    def delete_collection(request: Request) -> CollectionDeleted:
        collection_id = request.params.require_int("id")
        if store.draft(collection_id) is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        services.publisher.prepare_delete(collection_id)

        def locked() -> list[int]:
            previous = store.image_file(collection_id)
            affected = db.transaction(lambda: store.delete(collection_id))
            _remove_image(previous, services.config_directory, db)
            return affected

        affected = db.with_lock(locked)
        if affected:
            playout.rebuild(channel_ids=affected)
        return CollectionDeleted(channels=affected)

    def duplicate(request: Request) -> CollectionDetail:
        collection_id = request.params.require_int("id")
        draft = store.draft(collection_id)
        if draft is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        draft.title = prefix(draft.title + " (copy)", 80)
        draft.sortName = draft.sortName + " (copy)" if draft.sortName is not None else None
        # SWIFT-PARITY: not wrapped in `collectionError`, so a validation failure here is a 500 as in Swift.
        copy_id = db.transaction(lambda: store.create(draft, iso_now()))
        return detail(copy_id)

    def copy_from_jellyfin(request: Request) -> CollectionDetail:
        """Keeps the original single-copy behavior for existing clients."""
        collection_id = request.params.require_int("id")

        def body() -> int:
            rows = db.query("SELECT title FROM provider_collections WHERE id = ?", collection_id)
            if not rows:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            draft = jellyfin_snapshot(collection_id, rows[0].string("title") or "Collection", False)
            return store.create(draft, iso_now())

        # SWIFT-PARITY: not wrapped in `collectionError` either (a title over 80 characters is a 500).
        return detail(db.transaction(body))

    def import_from_jellyfin(request: Request) -> JellyfinImportResponse:
        from primetime.channels.channel_store import ChannelValidationError

        body = request.decode(JellyfinImportRequest)
        seen: set[int] = set()
        results: list[JellyfinImportResult] = []
        for collection_id in body.ids:
            if collection_id in seen:
                continue
            seen.add(collection_id)

            def snapshot(collection_id: int = collection_id) -> JellyfinImportResult:
                # Roll back only this snapshot if it fails, and make its source link atomic with the copy.
                sources = db.query("SELECT provider_id, title, missing FROM provider_collections WHERE id = ?",
                                   collection_id)
                provider_id = sources[0].string("provider_id") if sources else None
                if provider_id is None:
                    return JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.failed,
                                                message="This collection is no longer in the synced library.")
                existing = db.query("SELECT id FROM collections WHERE jellyfin_import_id = ?", provider_id)
                if existing and existing[0].int("id") is not None:
                    return JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.skipped,
                                                collectionID=existing[0].int("id"), message="Already imported.")
                if sources[0].int("missing") != 0:
                    return JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.failed,
                                                message="This collection is no longer in the synced library.")
                draft = jellyfin_snapshot(collection_id, sources[0].string("title") or "Collection", True)
                copy_id = store.create(draft, iso_now())
                db.run("UPDATE collections SET jellyfin_import_id = ? WHERE id = ?", provider_id, copy_id)
                return JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.imported,
                                            collectionID=copy_id)

            try:
                results.append(db.transaction(snapshot))
            except ChannelValidationError as error:
                results.append(JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.failed,
                                                    message=_description(error)))
            except Exception:  # noqa: BLE001
                results.append(JellyfinImportResult(jellyfinID=collection_id, status=JellyfinImportStatus.failed,
                                                    message="PrimeTime could not save this collection. Try again."))
        return JellyfinImportResponse(results=results)

    def jellyfin_collection(request: Request) -> JellyfinCollectionDetail:
        collection_id = request.params.require_int("id")
        rows = db.query("SELECT title, provider_id FROM provider_collections WHERE id = ?", collection_id)
        if not rows:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        row = rows[0]
        index = RuleIndex.load(db)
        draft = CollectionDraft(title=row.string("title") or "")
        entries = []
        for member in db.query("SELECT item_id FROM provider_collection_items WHERE collection_id = ? ORDER BY position",
                               collection_id):
            item = index.item(member.int("item_id"))
            if item is not None:
                entries.append(CollectionEntry(kind=CollectionStore.entry_kind(item), refID=item.id))
        draft.entries = entries
        resolved = store.detail_for_draft(0, draft, index, None, "")
        provider_id = row.string("provider_id")
        web_url = services.provider.web_url(provider_id) \
            if provider_id is not None and services.provider is not None else None
        return JellyfinCollectionDetail(id=collection_id, title=draft.title, webURL=web_url, items=resolved.items,
                                        usedBy=store.used_by(program_list.EntryKind("collection"), collection_id))

    # MARK: Channels from collections

    def channel_from_collection(request: Request) -> Any:
        """Picks the next free number and an order: in order for play-in-order, custom-sorted, TV or video
        collections, Random for sorted movie shelves."""
        collection_id = request.params.require_int("id")
        try:
            kind = request.decode(ChannelFromCollection).kind
        except Exception:  # noqa: BLE001 - Swift `try?`
            kind = pcollection
        order = OrderMode.custom
        if kind == program_list.EntryKind("collection"):
            rows = db.query("SELECT title FROM provider_collections WHERE id = ?", collection_id)
            if not rows:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            title = rows[0].string("title") or "Collection"
        else:
            draft = store.draft(collection_id)
            summary = store.summary(collection_id, RuleIndex.load(db)) if draft is not None else None
            if draft is None or summary is None:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            title = draft.title
            if draft.playback != "order" and draft.sortBy != "custom" and summary.type == "movie":
                order = OrderMode.random
        channel = ChannelDraft(name=title, orderMode=order, entries=[program_list.ChannelEntry(kind=kind,
                                                                                             refID=collection_id)])
        channel_id = collection_error(lambda: db.transaction(lambda: channels.create(channel, iso_now())))
        playout.rebuild(channel_id=channel_id)
        result = channels.detail(channel_id, playout.today())
        if result is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return result

    # MARK: Images

    def get_image(request: Request) -> Response:
        collection_id = request.params.require_int("id")
        file = store.image_file(collection_id)
        data = _contents(services.image_path(file)) if file is not None else None
        if file is None or data is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        content_type = next((key for key, ext in CollectionStore.image_types.items() if file.endswith("." + ext)),
                            "image/jpeg")
        return Response(200, [("Content-Type", content_type), ("Cache-Control", "max-age=604800"),
                              ("Content-Length", str(len(data)))], data)

    def put_image(request: Request) -> CollectionDetail:
        collection_id = request.params.require_int("id")
        if store.draft(collection_id) is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        parts = [part for part in (request.headers.get("Content-Type") or "").split(";") if part]
        content_type = parts[0].lower() if parts else ""
        ext = CollectionStore.image_types.get(content_type)
        if ext is None:
            raise HTTPError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Collection images can be PNG, JPEG or WebP.")
        data = request.read_body(CollectionStore.max_image_bytes + 1)
        if len(data) > CollectionStore.max_image_bytes:
            raise HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Images can be up to 4 MB.")
        if not data:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "The image is empty.")

        def locked() -> CollectionDetail:
            if store.draft(collection_id) is None:
                raise HTTPError(HTTPStatus.NOT_FOUND)
            _artwork().replace(data, f"collection-{collection_id}", ext, "images", services.config_directory, db,
                            lambda: store.image_file(collection_id),
                            lambda file: store.set_image_file(collection_id, file, iso_now()))
            return detail(collection_id)

        return db.with_lock(locked)

    def delete_image(request: Request) -> CollectionDetail:
        collection_id = request.params.require_int("id")

        def locked() -> CollectionDetail:
            previous = store.image_file(collection_id)
            store.set_image_file(collection_id, None, iso_now())
            result = detail(collection_id)
            _remove_image(previous, services.config_directory, db)
            return result

        return db.with_lock(locked)

    api.get("collections", list_collections)
    api.post("collections", create)
    api.post("collections/preview", preview)
    api.get("collections/:id", get_collection)
    api.put("collections/:id", put_collection)
    api.delete("collections/:id", delete_collection)
    api.post("collections/:id/duplicate", duplicate)
    api.post("collections/from-jellyfin/:id", copy_from_jellyfin)
    api.post("collections/from-jellyfin", import_from_jellyfin)
    api.get("jellyfin-collections/:id", jellyfin_collection)
    api.post("collections/:id/channel", channel_from_collection)
    api.get("collections/:id/image", get_image)
    api.put("collections/:id/image", put_image)
    api.delete("collections/:id/image", delete_image)


def _artwork() -> Any:
    from primetime.operations.artwork import Artwork
    return Artwork


def _remove_image(file: str | None, directory: str, db: Any) -> None:
    """`Artwork.remove(file, folder: "images", ...)`, which returns at once for no file; skipping the call then also
    keeps collection deletes working where the artwork module isn't importable."""
    if file is not None:
        _artwork().remove(file, "images", directory, db)


def _description(error: Exception) -> str:
    description = getattr(error, "description", None)
    return description if isinstance(description, str) else str(error)


def _contents(path: str) -> bytes | None:
    """`FileManager.default.contents(atPath:)`."""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


# Cross-area module, imported last so a circular import finds this module's names defined.
from primetime.programming import program_list  # noqa: E402
