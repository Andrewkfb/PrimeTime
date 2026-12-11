"""Port of `Rules/RetiredRules.swift`.

Retired watch-history rules (2026-12-04 Live TV overhaul). PrimeTime no longer filters by Watched or Unwatched or
sorts by Date Watched. Saved channels and collections that used them keep the ordered result they last resolved to,
captured once at the upgrade from the library cache as it was, until the operator saves a supported replacement. A
retired configuration is never re-evaluated, in whole or in part. Without a captured result it needs repair, and
channels that depend on it keep their committed airings.

The Python server only creates schema-12 databases or opens existing ones, so its migration policy clears the capture
marker on new databases instead of calling `capture_if_pending`; the capture is ported whole all the same.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.database.sqlite import Database, Row
from primetime.rules.rule_expression import RuleExpression, RuleSyntaxError
from primetime.rules.smart_rule import RETIRED_FIELD_KEYS, RETIRED_KEYWORDS, RuleItemType, SmartRule
from primetime.util import iso_now

if TYPE_CHECKING:
    from primetime.collections.collection_store import CollectionDraft
    from primetime.programming.program_list import ChannelEntry


@dataclass
class LegacySnapshotEntry:
    """Swift `LegacySnapshot.Entry`."""

    kind: program_list.EntryKind
    refID: int
    hand: bool
    rule: bool


@dataclass(kw_only=True)
class LegacySnapshot:
    """A captured result: collection entries in shelf order (empty for a channel rule entry) and the play order.
    Every key is required when decoding (Swift's synthesized `Decodable` ignores the defaults)."""

    Entry = LegacySnapshotEntry

    entries: list[LegacySnapshotEntry] = swiftjson.json_field(required=True, default_factory=list)
    itemIDs: list[int]
    fromRule: int = swiftjson.json_field(required=True, default=0)
    live: list[str] = swiftjson.json_field(required=True, default_factory=list)


@dataclass
class LegacyResult:
    """The retired settings a saved configuration uses and the result it keeps, if one was captured."""

    reasons: list[str]
    #: None: nothing was captured, so the configuration needs repair.
    snapshot: LegacySnapshot | None
    captured_at: str | None


@dataclass(init=False)
class RetiredSettingsStatus:
    """How a configuration that uses retired settings reads back: `retained` plays its captured result,
    `needsRepair` has none and plays nothing new. Build one from a `LegacyResult` (Swift `init(_ legacy:)`):
    `RetiredSettingsStatus(legacy)`."""

    #: watchedFilter and/or dateWatchedSort
    reasons: list[str]
    #: retained or needsRepair
    state: str
    capturedAt: str | None
    itemCount: int | None
    message: str

    def __init__(self, legacy: LegacyResult | None = None, *, reasons: list[str] | None = None,
                 state: str | None = None, capturedAt: str | None = None, itemCount: int | None = None,
                 message: str | None = None):
        if legacy is None:
            self.reasons = reasons or []
            self.state = state or ""
            self.capturedAt = capturedAt
            self.itemCount = itemCount
            self.message = message or ""
            return
        self.reasons = legacy.reasons
        self.capturedAt = legacy.captured_at
        self.itemCount = len(legacy.snapshot.itemIDs) if legacy.snapshot is not None else None
        what = RetiredSettingsStatus.describe(legacy.reasons)
        if legacy.snapshot is not None:
            self.state = "retained"
            self.message = f"{what} was removed. PrimeTime keeps the order it last resolved to until you choose a replacement."
        else:
            self.state = "needsRepair"
            self.message = (f"{what} was removed and no earlier result was saved. Choose a replacement; scheduled airings "
                            "stay as they are until then.")

    @staticmethod
    def describe(reasons: list[str]) -> str:
        watched, date_watched = RetiredRules.watchedFilter in reasons, RetiredRules.dateWatchedSort in reasons
        if watched and date_watched:
            return "The Watched filter and the Date Watched sort"
        if date_watched:
            return "The Date Watched sort"
        return "The Watched filter"


@dataclass
class _RuleKey:
    rule: SmartRule
    types: list[RuleItemType]


@dataclass
class _CollectionKey:
    entries: list[Any]
    rule: SmartRule | None
    ruleTypes: list[RuleItemType]
    sortBy: str
    direction: str


@dataclass
class _Original:
    rule: SmartRule
    ruleTypes: list[RuleItemType] | None


class RetiredRules:
    """Swift `enum RetiredRules` (a namespace)."""

    watchedFilter = "watchedFilter"
    dateWatchedSort = "dateWatchedSort"
    fieldKeys = RETIRED_FIELD_KEYS
    keywords = RETIRED_KEYWORDS
    #: Written by migration 11 and cleared once the capture has run, so a crash in between retries it.
    captureSetting = "retiredRuleCapture"

    saveMessage = ("Watched and Unwatched filters and the Date Watched sort were removed. "
                   "Choose a supported rule and sort.")

    # Snake-case aliases.
    watched_filter = watchedFilter
    date_watched_sort = dateWatchedSort
    field_keys = fieldKeys
    capture_setting = captureSetting
    save_message = saveMessage

    # MARK: Fingerprints

    @staticmethod
    def canonical(value: Any) -> str:
        """Sorted-keys JSON, byte-identical to Swift's `JSONEncoder` with `.sortedKeys`; "" if it can't encode."""
        try:
            return swiftjson.encode(value, sorted_keys=True)
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def fingerprint(rule: SmartRule | None = None, types: list[RuleItemType] | None = None, *,
                    collection: CollectionDraft | None = None) -> str:
        """`fingerprint(rule:types:)`: a channel rule entry's identity, the rule and the item types it looks at.
        `fingerprint(collection:)`: everything that decides a collection's members and order (title, artwork and
        playback settings are not part of it). Lowercase hex of the FNV-1a hash of the canonical JSON."""
        from primetime.core.logos import stable_hash

        if collection is not None:
            key: Any = _CollectionKey(entries=collection.entries, rule=collection.rule, ruleTypes=collection.ruleTypes,
                                      sortBy=str(collection.sortBy), direction=collection.direction)
        else:
            assert rule is not None
            key = _RuleKey(rule=rule, types=types if types is not None else list(RuleItemType.channelDefault))
        return format(stable_hash(RetiredRules.canonical(key)), "x")

    @staticmethod
    def uses_retired_terms(entry: ChannelEntry) -> bool:
        """Swift `usesRetiredTerms(_ entry: ChannelEntry)`."""
        return _kind_value(entry.kind) == "rule" and entry.rule is not None \
            and RuleExpression.uses_retired_terms(entry.rule)

    # MARK: Stored results

    @staticmethod
    def collection(id: int, draft: CollectionDraft, db: Database) -> LegacyResult:  # noqa: A002 - Swift label
        reasons = draft.retired_reasons
        rows = db.query("SELECT * FROM retired_rule_results WHERE scope = 'collection' AND key = ?", str(id))
        if not rows or rows[0].string("fingerprint") != RetiredRules.fingerprint(collection=draft):
            return LegacyResult(reasons=reasons, snapshot=None, captured_at=None)
        return LegacyResult(reasons=reasons, snapshot=RetiredRules._snapshot(rows[0]),
                            captured_at=rows[0].string("captured_at"))

    @staticmethod
    def rule_entry(entry: ChannelEntry, db: Database) -> LegacyResult:
        if entry.rule is None:
            return LegacyResult(reasons=[RetiredRules.watchedFilter], snapshot=None, captured_at=None)
        key = RetiredRules.fingerprint(entry.rule, entry.ruleTypes)
        rows = db.query("SELECT * FROM retired_rule_results WHERE scope = 'rule' AND key = ?", key)
        if not rows:
            return LegacyResult(reasons=[RetiredRules.watchedFilter], snapshot=None, captured_at=None)
        return LegacyResult(reasons=[RetiredRules.watchedFilter], snapshot=RetiredRules._snapshot(rows[0]),
                            captured_at=rows[0].string("captured_at"))

    @staticmethod
    def _snapshot(row: Row) -> LegacySnapshot | None:
        text = row.string("result")
        if text is None:
            return None
        try:
            return swiftjson.decode(LegacySnapshot, swiftjson.loads(text))
        except swiftjson.DecodeError:
            return None

    @staticmethod
    def remove_collection(id: int, db: Database) -> None:  # noqa: A002 - Swift label
        db.run("DELETE FROM retired_rule_results WHERE scope = 'collection' AND key = ?", str(id))

    @staticmethod
    def status(entry: ChannelEntry, db: Database) -> RetiredSettingsStatus | None:
        """Swift `status(of:db:)`: readback for a channel entry; None unless it, or the PrimeTime collection it
        names, uses retired settings."""
        kind = _kind_value(entry.kind)
        if kind == "rule":
            return RetiredSettingsStatus(RetiredRules.rule_entry(entry, db)) if RetiredRules.uses_retired_terms(entry) \
                else None
        if kind == "pcollection":
            from primetime.collections.collection_store import CollectionStore
            draft = CollectionStore(db).draft(entry.refID)
            if draft is None or draft.legacy is None:
                return None
            return RetiredSettingsStatus(draft.legacy)
        return None

    # MARK: Upgrade capture

    @staticmethod
    def capture_if_pending(db: Database, now: str | None = None) -> None:
        """Runs after the migrations when migration 11 asked for it: records each retired configuration's ordered
        result from the cached library, with the old meaning of Watched and Date Watched. Unknown personal data
        records no result."""
        from primetime.collections.collection_store import CollectionStore
        from primetime.rules.rule_engine import RuleIndex
        from primetime.sync.personal_data_cache import PersonalDataCache

        moment = iso_now() if now is None else now
        if not db.query("SELECT value FROM settings WHERE key = ?", RetiredRules.captureSetting):
            return

        def body() -> None:
            state = PersonalDataCache(db).state()
            known = getattr(state, "value", state) == "ready" \
                and bool(db.query("SELECT 1 FROM items WHERE missing = 0 LIMIT 1"))
            index = RuleIndex.load_fresh(db)
            store = CollectionStore(db)
            for row in db.query("SELECT id FROM collections ORDER BY id"):
                collection_id = row.int("id")
                draft = store.draft(collection_id)
                if draft is None or not draft.retired_reasons:
                    continue
                snapshot = store.capture_legacy(draft, index) if known else None
                RetiredRules._insert(db, "collection", str(collection_id), RetiredRules.fingerprint(collection=draft),
                                     draft.retired_reasons, draft, snapshot, moment)
            for row in db.query("SELECT rule, rule_types FROM channel_entries WHERE kind = 'rule' AND rule IS NOT NULL"):
                rule = _decoded(SmartRule, row.string("rule"))
                if rule is None or not RuleExpression.uses_retired_terms(rule):
                    continue
                types = _decoded(list[RuleItemType], row.string("rule_types"))
                snapshot = None
                if known:
                    try:
                        node = RuleExpression.node(rule, allow_retired=True)
                    except RuleSyntaxError:
                        node = None
                    if node is not None:
                        matches = index.evaluate(node, types if types is not None else RuleItemType.channelDefault)
                        snapshot = LegacySnapshot(itemIDs=[leaf for item in matches for leaf in index.leaves(item)])
                fingerprint = RetiredRules.fingerprint(rule, types)
                RetiredRules._insert(db, "rule", fingerprint, fingerprint, [RetiredRules.watchedFilter],
                                     _Original(rule=rule, ruleTypes=types), snapshot, moment)
            db.run("DELETE FROM settings WHERE key = ?", RetiredRules.captureSetting)

        db.transaction(body)

    @staticmethod
    def _insert(db: Database, scope: str, key: str, fingerprint: str, reasons: list[str], original: Any,
                snapshot: LegacySnapshot | None, now: str) -> None:
        # A result is captured once; a retried capture never replaces one.
        db.run("""\
INSERT OR IGNORE INTO retired_rule_results (scope, key, fingerprint, reasons, original, result, captured_at)
VALUES (?, ?, ?, ?, ?, ?, ?)""", scope, key, fingerprint, RetiredRules.canonical(reasons),
               RetiredRules.canonical(original), RetiredRules.canonical(snapshot) if snapshot is not None else None, now)

    # Snake-case aliases matching the Swift labels.
    ruleEntry = rule_entry
    usesRetiredTerms = uses_retired_terms
    removeCollection = remove_collection
    captureIfPending = capture_if_pending


def _kind_value(kind: Any) -> Any:
    return getattr(kind, "value", kind)


def _decoded(tp: Any, text: str | None) -> Any:
    """`text.flatMap { try? JSONDecoder().decode(tp, from: Data($0.utf8)) }`."""
    if text is None:
        return None
    try:
        return swiftjson.decode(tp, swiftjson.loads(text))
    except swiftjson.DecodeError:
        return None


__all__ = ["LegacyResult", "LegacySnapshot", "LegacySnapshotEntry", "RetiredRules", "RetiredSettingsStatus"]

# Cross-area module, imported last so a circular import finds this module's names defined. `LegacySnapshotEntry.kind`
# resolves `program_list.EntryKind` when it is first decoded.
from primetime.programming import program_list  # noqa: E402
