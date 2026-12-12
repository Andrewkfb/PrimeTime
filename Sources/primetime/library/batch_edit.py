"""Port of `Library/BatchEdit.swift`: one metadata change applied to many items, previewed and then applied
through Jellyfin.

Swift's instance `apply(to:)` is `MetadataEdit.apply(values)`, the static `apply(_:to:)` is
`MetadataEdit.apply_to_item(edits, item)`, and `MetadataEdit.values(_:)` (BatchUndo.swift) is
`MetadataEdit.metadata_values(item)`.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.web import HTTPError

if TYPE_CHECKING:
    from primetime.library.batch_undo import MetadataValues
    from primetime.web import Request, RouterGroup

# Swift `CharacterSet.whitespaces`: tab and the Unicode space separators.
_WHITESPACES = "\t                　"


class MetadataField(StrEnum):
    """Swift `MetadataEdit.Field`."""

    genres = "genres"
    tags = "tags"
    studios = "studios"
    officialRating = "officialRating"


def _strings(value: Any) -> list[str] | None:
    """Swift `value as? [String]`."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


@dataclass
class MetadataEdit:
    """Set, add or remove genres, tags or studios, or set or clear the content rating. Jellyfin stays the owner of
    metadata; PrimeTime sends the change through its API."""

    field: MetadataField
    #: set, add, remove or clear
    op: str
    values: list[str]

    def apply(self, values: list[str]) -> list[str]:
        """Swift `apply(to:)`: the list after this edit. Matching ignores case; added values keep their spelling."""
        cleaned = [stripped for value in self.values if (stripped := value.strip(_WHITESPACES))]
        if self.op == "set":
            return _dedupe(cleaned)
        if self.op == "add":
            return _dedupe(values + cleaned)
        if self.op == "remove":
            drop = {value.lower() for value in cleaned}
            return [value for value in values if value.lower() not in drop]
        if self.op == "clear":
            return []
        return values

    @property
    def is_valid(self) -> bool:
        if self.field is MetadataField.officialRating:
            return self.op == "clear" or (self.op == "set" and len(self.values) == 1)
        return self.op in ("set", "add", "remove", "clear") and (self.op == "clear" or bool(self.values))

    @staticmethod
    def apply_to_item(edits: list[MetadataEdit], item: dict[str, Any]) -> None:
        """Swift `apply(_:to:)`: applies the edits to an item's metadata as Jellyfin returns it (`Genres`, `Tags`,
        `Studios`, `OfficialRating`), in place."""
        for edit in edits:
            if edit.field is MetadataField.genres:
                item["Genres"] = edit.apply(_strings(item.get("Genres")) or [])
            elif edit.field is MetadataField.tags:
                item["Tags"] = edit.apply(_strings(item.get("Tags")) or [])
            elif edit.field is MetadataField.studios:
                item["Studios"] = [{"Name": name} for name in edit.apply(_studio_names(item))]
            elif edit.op == "clear":
                item["OfficialRating"] = None
            elif edit.values:
                item["OfficialRating"] = edit.values[0]
            else:
                item.pop("OfficialRating", None)  # Swift assigns `values.first`, nil removing the key.

    @staticmethod
    def metadata_values(item: dict[str, Any]) -> MetadataValues:
        """Swift `MetadataEdit.values(_:)` (BatchUndo.swift)."""
        rating = item.get("OfficialRating")
        return {"genres": _strings(item.get("Genres")) or [], "tags": _strings(item.get("Tags")) or [],
                "studios": _studio_names(item), "officialRating": [rating] if isinstance(rating, str) else []}


MetadataEdit.Field = MetadataField  # type: ignore[attr-defined]  # Swift `MetadataEdit.Field`


def _studio_names(item: dict[str, Any]) -> list[str]:
    studios = item.get("Studios")
    if not isinstance(studios, list) or not all(isinstance(studio, dict) for studio in studios):
        return []
    return [studio["Name"] for studio in studios if isinstance(studio.get("Name"), str)]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


@dataclass
class BatchRequest:
    itemIDs: list[int]
    edits: list[MetadataEdit]
    #: Omitted or false previews the change.
    apply: bool | None = None


@dataclass(kw_only=True)
class BatchItem:
    id: int
    title: str
    kind: str
    before: dict[str, list[str]]
    after: dict[str, list[str]]
    changed: bool
    error: str | None = None


@dataclass(kw_only=True)
class BatchResult:
    items: list[BatchItem]
    applied: bool
    changed: int
    failed: int
    batchID: str | None = None


def add_batch_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addBatchRoutes`: POST `library/batch`, GET `library/batches`, POST `library/batches/:id/revert`.
    Uses `services.db`, `services.provider`, `services.batch_editor`, `services.sync` and `services.log`."""
    from primetime.app import require_provider
    from primetime.library.batch_undo import RecentBatches
    db = services.db

    def _list(text: str | None) -> list[str]:
        if text is None:
            return []
        try:
            return swiftjson.decode(list[str], swiftjson.loads(text.encode("utf-8")))
        except swiftjson.DecodeError:
            return []

    def _record_batch(result: BatchResult) -> None:
        log = services.log
        if log is not None:
            from primetime.operations.operations import Event, Outcome
            log.record(Event.batch, Outcome.succeeded if result.failed == 0 else Outcome.failed)

    # Preview, then apply: each item is fetched from Jellyfin, changed and saved back, then re-synced.
    def batch(request: Request) -> BatchResult:
        body: BatchRequest = request.decode(BatchRequest)
        if not body.itemIDs or len(body.itemIDs) > 500:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Pick between 1 and 500 items.")
        if not body.edits or not all(edit.is_valid for edit in body.edits):
            raise HTTPError(HTTPStatus.BAD_REQUEST,
                            "Each change needs a field, an action and (except for Clear) a value.")
        items: list[tuple[BatchItem, str]] = []
        touched = {edit.field.value for edit in body.edits}
        for item_id in sorted(set(body.itemIDs)):
            rows = db.query("""
                SELECT id, title, kind, provider_id, genres, tags, studios, official_rating FROM items
                WHERE id = ? AND missing = 0 AND kind IN ('movie', 'series', 'episode', 'video')
                """, item_id)
            if not rows:
                continue
            row = rows[0]
            rating = row.string("official_rating")
            before = {"genres": _list(row.string("genres")), "tags": _list(row.string("tags")),
                      "studios": _list(row.string("studios")), "officialRating": [rating] if rating is not None else []}
            after = {key: list(value) for key, value in before.items()}
            for edit in body.edits:
                after[edit.field.value] = edit.apply(after.get(edit.field.value, []))
            before = {key: value for key, value in before.items() if key in touched}
            after = {key: value for key, value in after.items() if key in touched}
            items.append((BatchItem(id=item_id, title=row.string("title") or "", kind=row.string("kind") or "",
                                    before=before, after=after, changed=before != after, error=None),
                          row.string("provider_id") or ""))
        if body.apply is not True:
            entries = [entry for entry, _ in items]
            return BatchResult(items=entries, applied=False, changed=sum(1 for e in entries if e.changed), failed=0)
        provider = require_provider(services.provider)
        result = services.batch_editor.apply(items, body.edits, provider)
        services.sync.enqueue_changes(changed=[provider_id for _, provider_id in items], removed=[], delay=0)
        services.sync.flush_changes()
        _record_batch(result)
        return result

    def batches(_: Request) -> RecentBatches:
        return RecentBatches(batches=services.batch_editor.recent())

    def revert(request: Request) -> BatchResult:
        batch_id = request.params.require("id")
        result = services.batch_editor.revert(batch_id, require_provider(services.provider))
        ids = [provider_id for row in db.query("SELECT provider_id FROM metadata_undo WHERE batch_id = ?", batch_id)
               if (provider_id := row.string("provider_id")) is not None]
        services.sync.enqueue_changes(changed=ids, removed=[], delay=0)
        services.sync.flush_changes()
        _record_batch(result)
        return result

    api.post("library/batch", batch)
    api.get("library/batches", batches)
    api.post("library/batches/:id/revert", revert)
