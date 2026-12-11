"""Port of `Library/BatchUndo.swift`: recorded metadata batches and their revert.

The `ProviderItem.metadataValues`, `MetadataEdit.values(_:)` and `LibraryProvider.editItemRecorded` extensions live
on `ProviderItem.metadata_values`, `MetadataEdit.metadata_values` and `LibraryProvider.edit_item_recorded`.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING

from primetime import swiftjson
from primetime.database.sqlite import Database
from primetime.util import iso_now
from primetime.web import HTTPError

if TYPE_CHECKING:
    from primetime.library.batch_edit import BatchItem, BatchResult, MetadataEdit
    from primetime.providers.library_provider import LibraryProvider

#: Swift `MetadataValues`: field name -> values (`genres`, `tags`, `studios`, `officialRating`).
MetadataValues = dict[str, list[str]]


class BatchUndoError(Exception):
    """Swift `BatchUndoError`: `conflict()` or `busy()`."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind

    @classmethod
    def conflict(cls) -> BatchUndoError:
        return cls("conflict")

    @classmethod
    def busy(cls) -> BatchUndoError:
        return cls("busy")


@dataclass
class RecentBatch:
    id: str
    createdAt: str
    remaining: int


@dataclass
class RecentBatches:
    batches: list[RecentBatch]


_BUSY = "Another metadata batch is running."


class BatchEditor:
    """Swift `actor BatchEditor`: serializes apply and revert across requests. Provider writes remain outside SQLite
    transactions."""

    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.Lock()
        self._busy = False

    def _claim(self) -> None:
        with self._lock:
            if self._busy:
                raise HTTPError(HTTPStatus.CONFLICT, _BUSY)
            self._busy = True

    def _release(self) -> None:
        with self._lock:
            self._busy = False

    def apply(self, items: list[tuple[BatchItem, str]], edits: list[MetadataEdit],
              provider: LibraryProvider) -> BatchResult:
        from primetime.library.batch_edit import BatchResult
        self._claim()
        try:
            db = self.db
            batch = str(uuid.uuid4()).upper()
            db.run("INSERT INTO metadata_batches (id, created_at) VALUES (?, ?)", batch, iso_now())
            results: list[BatchItem] = []
            for item, provider_id in items:
                result = _copy_item(item)
                try:
                    def record(before: MetadataValues, after: MetadataValues, item: BatchItem = item,
                               provider_id: str = provider_id) -> None:
                        # Durable intent before the network write. Pending survives a disconnect or crash. (Swift
                        # writes these dictionaries in hash order; any key order reads back the same.)
                        db.run("INSERT INTO metadata_undo (batch_id, item_id, provider_id, before_json, after_json) "
                               "VALUES (?, ?, ?, ?, ?)", batch, item.id, provider_id, swiftjson.encode(before),
                               swiftjson.encode(after))

                    provider.edit_item_recorded(provider_id, edits, None, record)
                    db.run("UPDATE metadata_undo SET status = 'applied' WHERE batch_id = ? AND item_id = ?",
                           batch, item.id)
                    rows = db.query("SELECT before_json, after_json FROM metadata_undo WHERE batch_id = ? AND item_id = ?",
                                    batch, item.id)
                    if rows:
                        result.before = self._decode(rows[0].string("before_json"))
                        result.after = self._decode(rows[0].string("after_json"))
                        result.changed = result.before != result.after
                except Exception:  # noqa: BLE001
                    result.error = "Save failed or its result is uncertain. Revert is available for recorded items."
                results.append(result)
            return BatchResult(items=results, applied=True,
                               changed=sum(1 for r in results if r.error is None and r.changed),
                               failed=sum(1 for r in results if r.error is not None), batchID=batch)
        finally:
            self._release()

    def recent(self) -> list[RecentBatch]:
        return [RecentBatch(id=row.string("id"), createdAt=row.string("created_at"),
                            remaining=row.int("remaining") or 0)
                for row in self.db.query("""
            SELECT b.id, b.created_at, SUM(CASE WHEN u.status != 'reverted' THEN 1 ELSE 0 END) AS remaining
            FROM metadata_batches b JOIN metadata_undo u ON u.batch_id = b.id
            GROUP BY b.id ORDER BY b.created_at DESC LIMIT 20
            """)]

    def revert(self, batch: str, provider: LibraryProvider) -> BatchResult:
        from primetime.library.batch_edit import BatchItem, BatchResult, MetadataEdit, MetadataField
        self._claim()
        try:
            db = self.db
            rows = db.query("SELECT * FROM metadata_undo WHERE batch_id = ? AND status != 'reverted'", batch)
            if not rows:
                raise HTTPError(HTTPStatus.NOT_FOUND, "No remaining items in this batch.")
            results: list[BatchItem] = []
            for row in rows:
                item_id, provider_id = row.int("item_id"), row.string("provider_id")
                before, after = self._decode(row.string("before_json")), self._decode(row.string("after_json"))
                result = BatchItem(id=item_id, title=f"Item {item_id}", kind="", before=after, after=before,
                                   changed=True)
                try:
                    edits = [MetadataEdit(field=MetadataField(key), op="clear" if not value else "set", values=value)
                             for key, value in sorted(before.items())]
                    found = provider.items([provider_id])
                    current = None if not found else {key: value for key, value in found[0].metadata_values.items()
                                                      if key in before}
                    if current != before:
                        provider.edit_item_recorded(provider_id, edits, after, lambda b, a: None)
                    db.run("UPDATE metadata_undo SET status = 'reverted' WHERE batch_id = ? AND item_id = ?",
                           batch, item_id)
                except BatchUndoError as error:
                    if error.kind != "conflict":
                        result.error = "Jellyfin couldn't revert this item. Retry when available."
                    else:
                        result.error = ("Metadata changed since this batch. Revert skipped it to preserve the newer "
                                        "edit.")
                except Exception:  # noqa: BLE001
                    result.error = "Jellyfin couldn't revert this item. Retry when available."
                results.append(result)
            return BatchResult(items=results, applied=True, changed=sum(1 for r in results if r.error is None),
                               failed=sum(1 for r in results if r.error is not None), batchID=batch)
        finally:
            self._release()

    @staticmethod
    def _decode(text: str | None) -> MetadataValues:
        return swiftjson.decode(dict[str, list[str]], swiftjson.loads((text or "").encode("utf-8")))


def _copy_item(item: BatchItem) -> BatchItem:
    import dataclasses
    return dataclasses.replace(item, before=dict(item.before), after=dict(item.after))
