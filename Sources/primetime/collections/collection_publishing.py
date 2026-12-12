"""Port of `Collections/CollectionPublishing.swift`: mirroring a Smart Rule collection to a Jellyfin collection."""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from primetime.collections.collection_store import CollectionStore
from primetime.database.sqlite import Database
from primetime.rules.retired_rules import RetiredSettingsStatus
from primetime.rules.rule_engine import RuleIndex
from primetime.rules.rule_expression import RuleExpression
from primetime.rules.swift_text import string_key
from primetime.util import iso_now
from primetime.web import HTTPError, Request, RouterGroup


class PublicationError(Exception):
    """A publishing failure whose description is safe to store and show."""

    def __init__(self, description: str):
        super().__init__(description)
        self.description = description

    def __str__(self) -> str:
        return self.description


@dataclass
class PublicationStatus:
    enabled: bool
    lastPublished: str | None
    message: str


class CollectionPublisher:
    """Serializes writes to each owned mirror, coalescing changes made while provider requests run (Swift actor
    `CollectionPublisher`; its `busy`/`pending` sets are guarded by a lock)."""

    def __init__(self, db: Database, provider: Any = None):
        self.db = db
        #: A `primetime.providers.library_provider.LibraryProvider`, or None.
        self.provider = provider
        self._lock = threading.Lock()
        self._busy: set[int] = set()
        self._pending: set[int] = set()

    def status(self, id: int) -> PublicationStatus:  # noqa: A002 - Swift label
        rows = self.db.query("SELECT * FROM collection_publications WHERE collection_id = ?", id)
        row = rows[0] if rows else None
        enabled = row.bool("enabled") if row is not None else None
        message = row.string("message") if row is not None else None
        return PublicationStatus(enabled=enabled if enabled is not None else False,
                                 lastPublished=row.string("last_published") if row is not None else None,
                                 message=message if message is not None else "Not published")

    def configure(self, id: int, enabled: bool) -> PublicationStatus:  # noqa: A002 - Swift label
        from primetime.app import require_provider

        with self._lock:
            busy = id in self._busy
        if busy:
            raise HTTPError(HTTPStatus.CONFLICT, "Publishing is in progress. Try again when it finishes.")
        draft = CollectionStore(self.db).draft(id)
        if draft is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        if enabled:
            if draft.rule is None:
                raise HTTPError(HTTPStatus.BAD_REQUEST, "Save a Smart Rule before publishing this collection.")
            require_provider(self.provider)
            self.db.run("INSERT OR IGNORE INTO collection_publications (collection_id, marker) VALUES (?, ?)", id,
                        str(uuid.uuid4()).lower())
        self.db.run("UPDATE collection_publications SET enabled = ?, message = ? WHERE collection_id = ?", enabled,
                    "Publishing…" if enabled else "Publishing stopped. The Jellyfin copy is retained.", id)
        if enabled:
            self.refresh(id)
        return self.status(id)

    def prepare_delete(self, id: int) -> None:  # noqa: A002 - Swift label
        """Stop before deleting the local source; never delete provider data implicitly."""
        with self._lock:
            busy = id in self._busy
        if busy:
            raise HTTPError(HTTPStatus.CONFLICT, "Publishing is in progress. Retry deletion after it finishes.")
        self.db.run("UPDATE collection_publications SET enabled = 0 WHERE collection_id = ?", id)

    def refresh_all(self) -> None:
        try:
            ids = [collection_id for row in
                   self.db.query("SELECT collection_id FROM collection_publications WHERE enabled = 1")
                   if (collection_id := row.int("collection_id")) is not None]
        except Exception:  # noqa: BLE001 - Swift `try?`
            ids = []
        for collection_id in ids:
            self.refresh(collection_id)

    def refresh(self, id: int) -> None:  # noqa: A002 - Swift label
        with self._lock:
            if id in self._busy:
                self._pending.add(id)
                return
            self._busy.add(id)
        try:
            while True:
                with self._lock:
                    self._pending.discard(id)
                try:
                    self._publish(id)
                except Exception as error:  # noqa: BLE001
                    # Arbitrary provider/transport descriptions can contain credentials.
                    message = error.description if isinstance(error, PublicationError) else \
                        "Publishing failed. Check Jellyfin availability and permissions, then retry."
                    try:
                        self.db.run("UPDATE collection_publications SET message = ? WHERE collection_id = ?", message, id)
                    except Exception:  # noqa: BLE001 - Swift `try?`
                        pass
                with self._lock:
                    if id not in self._pending:
                        self._busy.discard(id)
                        return
        except BaseException:
            with self._lock:
                self._busy.discard(id)
            raise

    def _publish(self, id: int) -> None:  # noqa: A002 - Swift label
        provider = self.provider
        if provider is None:
            return
        publications = self.db.query("SELECT * FROM collection_publications WHERE collection_id = ? AND enabled = 1", id)
        if not publications:
            return
        publication = publications[0]
        info = provider.collection_publishing_info()
        saved = publication.string("server_id")
        if saved is not None and saved != info.server_id:
            raise PublicationError("Jellyfin server identity changed. Restore the original provider before refreshing "
                                   "this mirror.")
        # Persist identity before the first external write, including failure/retry cases.
        self.db.run("UPDATE collection_publications SET server_id = ? WHERE collection_id = ?", info.server_id, id)
        store = CollectionStore(self.db)
        draft = store.draft(id)
        if draft is None or draft.rule is None:
            self.db.run("UPDATE collection_publications SET enabled = 0, message = 'Smart Rule removed. The Jellyfin copy "
                        "is retained.' WHERE collection_id = ?", id)
            return
        if draft.legacy is not None:
            # Never mirror an empty shelf for a removed Watched filter or sort that has no saved result.
            if draft.legacy.snapshot is None:
                self.db.run("UPDATE collection_publications SET message = ? WHERE collection_id = ?",
                            RetiredSettingsStatus(draft.legacy).message, id)
                return
        else:
            RuleExpression.node(draft.rule)
        index = RuleIndex.load(self.db)
        entries = store.resolve(draft, index)
        ids: set[str] = set()
        unsupported: dict[str, int] = {}
        for resolved in entries:
            entry = resolved.entry
            kind = getattr(entry.kind, "value", entry.kind)
            provider_id = None
            if kind in info.supported_kinds:
                item = index.item(entry.refID)
                if item is not None:
                    rows = self.db.query("SELECT provider_id FROM items WHERE id = ? AND missing = 0", item.id)
                    provider_id = rows[0].string("provider_id") if rows else None
            if provider_id is None:
                unsupported[kind] = unsupported.get(kind, 0) + 1
                continue
            ids.add(provider_id)
        remote = provider.mirror_collection(publication.string("marker"), publication.string("remote_id"), draft.title,
                                            sorted(ids, key=string_key))
        skipped = ", ".join(f"{unsupported[kind]} {kind}" for kind in sorted(unsupported, key=string_key))
        message = f"Published {len(ids)} items to Jellyfin {info.version}." + \
            ("" if not skipped else f" Unsupported or unavailable entries omitted: {skipped}.")
        self.db.run("UPDATE collection_publications SET remote_id = ?, last_published = ?, message = ? "
                    "WHERE collection_id = ?", remote, iso_now(), message, id)

    # Swift-cased aliases.
    prepareDelete = prepare_delete
    refreshAll = refresh_all


@dataclass
class _Configure:
    enabled: bool


def add_publication_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addPublicationRoutes(_:services:)`. Uses `services.db` and `services.publisher`."""

    def get_publication(request: Request) -> PublicationStatus:
        collection_id = request.params.require_int("id")
        if CollectionStore(services.db).draft(collection_id) is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        return services.publisher.status(collection_id)

    def put_publication(request: Request) -> PublicationStatus:
        body = request.decode(_Configure)
        return services.publisher.configure(request.params.require_int("id"), body.enabled)

    api.get("collections/:id/publication", get_publication)
    api.put("collections/:id/publication", put_publication)
