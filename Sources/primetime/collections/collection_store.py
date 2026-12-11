"""Port of `Collections/CollectionStore.swift`.

PrimeTime collections: one feature for shelves, play-in-order lists and rule-based sets. Entries point at PrimeTime's
cache IDs (which keep the provider ID and path), like channel entries.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import StrEnum
from http import HTTPStatus
from typing import Any

from primetime import swiftjson
from primetime.database.sqlite import Database
from primetime.rules.retired_rules import LegacyResult, LegacySnapshot, LegacySnapshotEntry, RetiredRules, RetiredSettingsStatus
from primetime.rules.rule_engine import RuleIndex, RuleItem
from primetime.rules.rule_expression import RuleExpression, RuleSyntaxError
from primetime.rules.smart_rule import RuleItemType, SmartRule
from primetime.rules.swift_text import character_count, string_key, swift_lower, swift_round, trim_whitespaces
from primetime.util import URLComponents, trim_whitespace
from primetime.web import HTTPError

_INFINITY = float("inf")


class CollectionSort(StrEnum):
    """`watched` (Date Watched) is retired: it still decodes so saved collections keep their captured order."""

    custom = "custom"
    alpha = "alpha"
    release = "release"
    added = "added"
    updated = "updated"
    watched = "watched"
    favorited = "favorited"
    rating = "rating"
    duration = "duration"


@dataclass(frozen=True)
class CollectionEntry:
    #: movie, series, episode, video or videoGroup
    kind: program_list.EntryKind
    refID: int


def _collection_default() -> list[RuleItemType]:
    return list(RuleItemType.collectionDefault)


@dataclass
class CollectionDraft:
    """The body of a collection create or save."""

    title: str
    sortName: str | None = None
    entries: list[CollectionEntry] = field(default_factory=list)
    rule: SmartRule | None = None
    ruleTypes: list[RuleItemType] = field(default_factory=_collection_default)
    sortBy: CollectionSort = CollectionSort.custom
    #: forward or reverse
    direction: str = "forward"
    #: order (Play in order) or browse
    playback: str = "browse"
    imageURL: str | None = None
    #: Attached when the saved collection uses a retired filter or sort; never encoded.
    legacy: LegacyResult | None = swiftjson.json_field(omit=True, default=None)

    @property
    def retired_reasons(self) -> list[str]:
        """watchedFilter and/or dateWatchedSort; empty for a supported configuration."""
        reasons: list[str] = []
        if self.rule is not None and RuleExpression.uses_retired_terms(self.rule):
            reasons.append(RetiredRules.watchedFilter)
        if self.sortBy == CollectionSort.watched:
            reasons.append(RetiredRules.dateWatchedSort)
        return reasons

    @classmethod
    def from_json(cls, value: Any) -> CollectionDraft:
        """`title` is required; every other key may be missing or null (Swift `decodeIfPresent`)."""
        if type(value) is not dict:
            if value is None:
                raise swiftjson.DecodeError.value_not_found()
            raise swiftjson.DecodeError.type_mismatch("Dictionary<String, Any>")
        if "title" not in value:
            raise swiftjson.DecodeError.key_not_found("title")
        draft = cls(title=_decode_key(value, "title", str))
        draft.sortName = _if_present(value, "sortName", str, None)
        draft.entries = _if_present(value, "entries", list[CollectionEntry], None) or []
        draft.rule = _if_present(value, "rule", SmartRule, None)
        types = _if_present(value, "ruleTypes", list[RuleItemType], None)
        draft.ruleTypes = types if types is not None else _collection_default()
        draft.sortBy = _if_present(value, "sortBy", CollectionSort, CollectionSort.custom)
        draft.direction = _if_present(value, "direction", str, "forward")
        draft.playback = _if_present(value, "playback", str, "browse")
        draft.imageURL = _if_present(value, "imageURL", str, None)
        return draft


def _decode_key(container: dict[str, Any], key: str, tp: Any) -> Any:
    try:
        return swiftjson.decode(tp, container[key])
    except swiftjson.DecodeError as error:
        error.path.insert(0, key)
        raise


def _if_present(container: dict[str, Any], key: str, tp: Any, default: Any) -> Any:
    if container.get(key) is None:
        return default
    return _decode_key(container, key, tp)


@dataclass
class ResolvedEntry:
    """A resolved entry: something picked by hand, a rule match, or both."""

    entry: CollectionEntry
    hand: bool
    rule: bool


@dataclass
class CollectionPlay:
    """What a collection plays, in order (also the order a channel follows when its switch is on)."""

    item_ids: list[int]
    seconds: int
    skipped: int
    from_rule: int
    #: Shows and video groups added by hand: new episodes and videos join automatically.
    live: list[str]


@dataclass
class CollectionSummary:
    id: int
    title: str
    sortName: str | None
    #: movie, tv, video, mixed or empty
    type: str
    countText: str
    smart: bool
    playback: str
    imageURL: str | None
    updatedAt: str
    #: retained or needsRepair when the collection uses a removed Watched filter or Date Watched sort.
    repair: str | None


@dataclass
class CollectionItemInfo:
    kind: program_list.EntryKind
    refID: int
    title: str
    subtitle: str | None
    imageURL: str | None
    hand: bool
    rule: bool
    #: A whole show or video group added by hand.
    live: bool
    liveCount: int | None
    #: ok, empty or missing
    status: str


@dataclass
class PlayRow:
    itemID: int
    title: str
    subtitle: str | None
    offset: int
    seconds: int


@dataclass
class UsedByChannel:
    id: int
    number: int
    name: str


@dataclass
class CollectionDetail:
    id: int
    draft: CollectionDraft
    summary: CollectionSummary
    items: list[CollectionItemInfo]
    plays: list[PlayRow]
    playCount: int
    playSeconds: int
    skipped: int
    fromRule: int
    live: list[str]
    ruleMatches: int
    ruleSummary: str | None
    ruleError: str | None
    #: Why the saved sort can't be applied (a removed Date Watched sort).
    sortError: str | None
    usedBy: list[UsedByChannel]
    hasUploadedImage: bool
    #: Set when the collection uses a removed Watched filter or Date Watched sort.
    retired: RetiredSettingsStatus | None


def _seconds(minutes: float | None) -> int:
    """`Int(((minutes ?? 0) * 60).rounded())`."""
    return int(swift_round((minutes or 0.0) * 60))


def _text_key(text: str) -> tuple[int, Any]:
    """Swift `Key.text`; text keys sort before number keys (the enum's case order)."""
    return (0, string_key(text))


def _number_key(number: float) -> tuple[int, Any]:
    return (1, number)


class CollectionStore:
    max_image_bytes = 4 * 1024 * 1024
    image_types = {"image/png": "png", "image/webp": "webp", "image/jpeg": "jpg"}
    maxImageBytes = max_image_bytes
    imageTypes = image_types

    def __init__(self, db: Database):
        self.db = db

    # MARK: Reading

    def draft(self, id: int) -> CollectionDraft | None:  # noqa: A002 - Swift label
        rows = self.db.query("SELECT * FROM collections WHERE id = ?", id)
        if not rows:
            return None
        row = rows[0]
        draft = CollectionDraft(title=row.string("title") or "")
        draft.sortName = row.string("sort_name")
        draft.rule = _decoded(SmartRule, row.string("rule"))
        types = _decoded(list[RuleItemType], row.string("rule_types"))
        draft.ruleTypes = types if types is not None else []
        try:
            draft.sortBy = CollectionSort(row.string("sort_by") or "")
        except ValueError:
            draft.sortBy = CollectionSort.custom
        draft.direction = row.string("direction") or "forward"
        draft.playback = row.string("playback") or "browse"
        draft.imageURL = row.string("image_url")
        entries = []
        for entry in self.db.query("SELECT kind, ref_id FROM collection_entries WHERE collection_id = ? ORDER BY position",
                                   id):
            kind = _entry_kind(entry.string("kind") or "")
            if kind is not None:
                entries.append(CollectionEntry(kind=kind, refID=entry.int("ref_id")))
        draft.entries = entries
        self.attach_legacy(draft, id)
        return draft

    def attach_legacy(self, draft: CollectionDraft, id: int | None) -> None:  # noqa: A002 - Swift label
        """Gives a draft that uses retired settings the result saved for this collection, when the draft still
        matches it (Swift `attachLegacy(_:id:)`, which takes the draft `inout`; this sets `draft.legacy`)."""
        reasons = draft.retired_reasons
        if not reasons:
            draft.legacy = None
            return
        if id is None or id <= 0:
            draft.legacy = LegacyResult(reasons=reasons, snapshot=None, captured_at=None)
            return
        draft.legacy = RetiredRules.collection(id, draft, self.db)

    def summaries(self, index: RuleIndex) -> list[CollectionSummary]:
        summaries = [summary for row in self.db.query("SELECT id FROM collections")
                     if (summary := self.summary(row.int("id"), index)) is not None]
        return sorted(summaries, key=lambda s: string_key(self._sort_key(s.sortName if s.sortName is not None else s.title)))

    def summary(self, id: int, index: RuleIndex) -> CollectionSummary | None:  # noqa: A002 - Swift label
        draft = self.draft(id)
        rows = self.db.query("SELECT image_file, updated_at FROM collections WHERE id = ?", id) if draft else []
        if draft is None or not rows:
            return None
        resolved = self.resolve(draft, index)
        return self._summary(id, draft, resolved, index, rows[0].string("image_file"), rows[0].string("updated_at") or "")

    def _summary(self, id: int, draft: CollectionDraft, resolved: list[ResolvedEntry],  # noqa: A002
                 index: RuleIndex, image_file: str | None, updated_at: str) -> CollectionSummary:
        from primetime.core.logos import stable_hash

        kind = CollectionStore.type_of(resolved)
        play = self.play(draft, resolved, index)
        image_url = (f"/api/collections/{id}/image?v={stable_hash(image_file + updated_at) % 1_000_000}"
                     if image_file is not None else draft.imageURL)
        return CollectionSummary(
            id=id, title=draft.title, sortName=draft.sortName, type=kind,
            countText=CollectionStore.count_text(resolved, kind, play), smart=draft.rule is not None,
            playback=draft.playback, imageURL=image_url, updatedAt=updated_at,
            repair=RetiredSettingsStatus(draft.legacy).state if draft.legacy is not None else None)

    def detail(self, id: int, index: RuleIndex, draft: CollectionDraft | None = None,  # noqa: A002 - Swift label
               image_file: str | None = None, updated_at: str = "") -> CollectionDetail | None:
        """Swift `detail(id:index:)`, or with `draft`, `detail(id:draft:index:imageFile:updatedAt:)` (a detail for any
        draft, saved or not; the editor previews unsaved changes this way)."""
        if draft is not None:
            return self.detail_for_draft(id, draft, index, image_file, updated_at)
        saved = self.draft(id)
        rows = self.db.query("SELECT image_file, updated_at FROM collections WHERE id = ?", id) if saved else []
        if saved is None or not rows:
            return None
        return self.detail_for_draft(id, saved, index, rows[0].string("image_file"), rows[0].string("updated_at") or "")

    def detail_for_draft(self, id: int, draft: CollectionDraft, index: RuleIndex,  # noqa: A002 - Swift label
                         image_file: str | None, updated_at: str) -> CollectionDetail:
        draft = copy.copy(draft)
        if draft.legacy is None:
            self.attach_legacy(draft, id)
        resolved = self.resolve(draft, index)
        play = self.play(draft, resolved, index)
        offset = 0
        plays: list[PlayRow] = []
        for item_id in play.item_ids[:40]:
            item = index.item(item_id)
            seconds = _seconds(item.runtime_minutes if item is not None else None)
            plays.append(PlayRow(itemID=item_id, title=CollectionStore.display_title(item) if item is not None else "",
                                 subtitle=CollectionStore.play_subtitle(item) if item is not None else None,
                                 offset=offset, seconds=seconds))
            offset += seconds
        rule_error: str | None = None
        if draft.rule is not None:
            try:
                RuleExpression.node(draft.rule)
            except RuleSyntaxError as error:
                rule_error = error.message
        sort_error: str | None = None
        if draft.legacy is not None:
            status = RetiredSettingsStatus(draft.legacy)
            if RetiredRules.watchedFilter in draft.legacy.reasons:
                rule_error = status.message
            if RetiredRules.dateWatchedSort in draft.legacy.reasons:
                sort_error = status.message
        return CollectionDetail(
            id=id, draft=draft,
            summary=self._summary(id, draft, resolved, index, image_file, updated_at),
            items=[self._describe(entry, index) for entry in resolved], plays=plays, playCount=len(play.item_ids),
            playSeconds=play.seconds, skipped=play.skipped, fromRule=play.from_rule, live=play.live,
            ruleMatches=sum(1 for entry in resolved if entry.rule and not entry.hand),
            ruleSummary=RuleExpression.summary(draft.rule) if draft.rule is not None else None,
            ruleError=rule_error, sortError=sort_error,
            usedBy=self.used_by(_entry_kind("pcollection"), id), hasUploadedImage=image_file is not None,
            retired=RetiredSettingsStatus(draft.legacy) if draft.legacy is not None else None)

    def used_by(self, kind: Any, ref_id: int) -> list[UsedByChannel]:
        return [UsedByChannel(id=row.int("id"), number=row.int("number"), name=row.string("name"))
                for row in self.db.query("""\
SELECT DISTINCT c.id, c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
WHERE e.kind = ? AND e.ref_id = ? ORDER BY c.number""", _kind_value(kind), ref_id)]

    # MARK: Resolution

    def resolve(self, draft: CollectionDraft, index: RuleIndex, forward: bool = False) -> list[ResolvedEntry]:
        """Hand-picked entries first, then rule matches not already covered (a hand-picked show covers its episodes,
        a hand-picked group its videos), in shelf order."""
        if draft.retired_reasons:
            # Retired settings are never re-evaluated: the captured shelf, or nothing until repaired.
            snapshot = draft.legacy.snapshot if draft.legacy is not None else None
            entries = [ResolvedEntry(entry=CollectionEntry(kind=entry.kind, refID=entry.refID), hand=entry.hand,
                                     rule=entry.rule) for entry in (snapshot.entries if snapshot is not None else [])]
            return entries[::-1] if forward and draft.direction == "reverse" else entries
        return self._evaluate(draft, index, forward, False)

    def _evaluate(self, draft: CollectionDraft, index: RuleIndex, forward: bool,
                  allow_retired: bool) -> list[ResolvedEntry]:
        series, video_group = _entry_kind("series"), _entry_kind("videoGroup")
        seen: dict[CollectionEntry, int] = {}
        resolved: list[ResolvedEntry] = []
        whole_shows: set[int] = set()
        whole_groups: set[int] = set()
        for entry in draft.entries:
            if entry in seen:
                continue
            seen[entry] = len(resolved)
            resolved.append(ResolvedEntry(entry=entry, hand=True, rule=False))
            if entry.kind == series:
                whole_shows.add(entry.refID)
            if entry.kind == video_group:
                whole_groups.add(entry.refID)
        hand_count = len(resolved)
        node = None
        if draft.rule is not None:
            try:
                node = RuleExpression.node(draft.rule, allow_retired=allow_retired)
            except RuleSyntaxError:
                node = None
        if node is not None:
            for item in index.evaluate(node, draft.ruleTypes):
                entry = CollectionEntry(kind=CollectionStore.entry_kind(item), refID=item.id)
                position = seen.get(entry)
                if position is not None:
                    resolved[position].rule = True
                    continue
                if item.kind == "episode" and item.series_id is not None and item.series_id in whole_shows:
                    continue
                if item.kind == "video" and any(item.id in index.all_videos_by_group.get(group, [])
                                                for group in whole_groups):
                    continue
                seen[entry] = len(resolved)
                resolved.append(ResolvedEntry(entry=entry, hand=False, rule=True))
        if draft.sortBy == CollectionSort.custom:
            extra = sorted(resolved[hand_count:], key=lambda r: self._entry_key(r.entry, CollectionSort.alpha, index))
            resolved = resolved[:hand_count] + extra
        else:
            resolved = sorted(resolved, key=lambda r: (self._entry_key(r.entry, draft.sortBy, index),
                                                       self._entry_key(r.entry, CollectionSort.alpha, index)))
        if draft.direction == "reverse" and not forward:
            resolved.reverse()
        return resolved

    def play(self, draft: CollectionDraft, resolved: list[ResolvedEntry] | None = None,
             index: RuleIndex | None = None) -> CollectionPlay:
        """The play order: each entry's playable items (live shows and groups expand), deduplicated. Sorts other than
        Custom go item by item. Swift `play(_:resolved:index:)`; `index` is required."""
        if isinstance(resolved, RuleIndex) and index is None:
            resolved, index = None, resolved
        if index is None:
            raise TypeError("play() needs an index")
        if draft.retired_reasons:
            # The captured play order; items gone from the library or no longer playable are skipped.
            snapshot = draft.legacy.snapshot if draft.legacy is not None else None
            ids: list[int] = []
            skipped = 0
            for item_id in (snapshot.itemIDs if snapshot is not None else []):
                item = index.item(item_id)
                if item is not None and item.playable:
                    ids.append(item_id)
                else:
                    skipped += 1
            seconds = self._total_seconds(ids, index)
            return CollectionPlay(item_ids=ids, seconds=seconds, skipped=skipped,
                                  from_rule=snapshot.fromRule if snapshot is not None else 0,
                                  live=snapshot.live if snapshot is not None else [])
        return self._evaluate_play(draft, resolved, index, False)

    def capture_legacy(self, draft: CollectionDraft, index: RuleIndex) -> LegacySnapshot:
        """The upgrade capture: the collection's shelf and play order with the old meaning of its retired settings."""
        shelf = self._evaluate(draft, index, False, True)
        play = self._evaluate_play(draft, shelf, index, True)
        return LegacySnapshot(entries=[LegacySnapshotEntry(kind=resolved.entry.kind, refID=resolved.entry.refID,
                                                           hand=resolved.hand, rule=resolved.rule) for resolved in shelf],
                              itemIDs=play.item_ids, fromRule=play.from_rule, live=play.live)

    @staticmethod
    def _total_seconds(ids: list[int], index: RuleIndex) -> int:
        total = 0
        for item_id in ids:
            item = index.item(item_id)
            total += _seconds(item.runtime_minutes if item is not None else None)
        return total

    def _evaluate_play(self, draft: CollectionDraft, resolved: list[ResolvedEntry] | None, index: RuleIndex,
                       allow_retired: bool) -> CollectionPlay:
        if resolved is not None:
            entries = resolved[::-1] if draft.direction == "reverse" else resolved
        else:
            entries = self._evaluate(draft, index, True, allow_retired)
        live_kinds = (_entry_kind("series"), _entry_kind("videoGroup"))
        seen: set[int] = set()
        ids: list[int] = []
        skipped = 0
        from_rule = 0
        live: list[str] = []
        for entry in entries:
            if entry.hand and entry.entry.kind in live_kinds:
                name = self._title(entry.entry, index)
                if name is not None:
                    live.append(name)
            for leaf in self._candidates(entry.entry, index):
                if leaf.id in seen:
                    continue
                seen.add(leaf.id)
                if not leaf.playable:
                    skipped += 1
                    continue
                if not entry.hand:
                    from_rule += 1
                ids.append(leaf.id)
        if draft.sortBy != CollectionSort.custom:
            order = {item_id: offset for offset, item_id in enumerate(ids)}
            ids.sort(key=lambda item_id: (CollectionStore._key(index.item(item_id), draft.sortBy), order[item_id]))
        if draft.direction == "reverse":
            ids.reverse()
        return CollectionPlay(item_ids=ids, seconds=self._total_seconds(ids, index), skipped=skipped,
                              from_rule=from_rule, live=live)

    @staticmethod
    def _candidates(entry: CollectionEntry, index: RuleIndex) -> list[RuleItem]:
        """Every item an entry stands for, playable or not (so skipped files can be counted)."""
        kind = _kind_value(entry.kind)
        if kind == "series":
            ids = index.all_episodes_by_series.get(entry.refID, [])
        elif kind == "videoGroup":
            ids = index.all_videos_by_group.get(entry.refID, [])
        else:
            ids = [entry.refID]
        return [item for item_id in ids if (item := index.item(item_id)) is not None]

    @staticmethod
    def entry_kind(item: RuleItem) -> Any:
        """The `EntryKind` a rule item is listed as."""
        return _entry_kind({"series": "series", "episode": "episode", "video": "video"}.get(item.kind, "movie"))

    def _title(self, entry: CollectionEntry, index: RuleIndex) -> str | None:
        if _kind_value(entry.kind) == "videoGroup":
            try:
                rows = self.db.query("SELECT name FROM video_groups WHERE id = ?", entry.refID)
            except Exception:  # noqa: BLE001 - Swift `try?`
                return None
            return rows[0].string("name") if rows else None
        item = index.item(entry.refID)
        return item.title if item is not None else None

    @staticmethod
    def type_of(resolved: list[ResolvedEntry]) -> str:
        """Swift `type(of:)`: movies, TV, videos or mixed, from what the collection holds."""
        groups = set()
        for entry in resolved:
            kind = _kind_value(entry.entry.kind)
            groups.add("movie" if kind == "movie" else "tv" if kind in ("series", "episode") else "video")
        if not groups:
            return "empty"
        return "mixed" if len(groups) > 1 else next(iter(groups))

    @staticmethod
    def count_text(resolved: list[ResolvedEntry], type: str, play: CollectionPlay) -> str:  # noqa: A002
        def plural(count: int, word: str) -> str:
            return f"1 {word}" if count == 1 else f"{count} {word}s"

        if type == "movie":
            return plural(len(resolved), "movie")
        if type == "video":
            return plural(len(play.item_ids), "video")
        if type == "tv":
            if all(_kind_value(entry.entry.kind) == "series" for entry in resolved):
                return plural(len(resolved), "show")
            return plural(len(play.item_ids), "episode")
        return plural(len(resolved), "item")

    # MARK: Sorting

    @staticmethod
    def _key(item: RuleItem | None, sort: CollectionSort) -> tuple[int, Any]:
        """Sort keys where ascending is the forward order (newest, highest and most recent sorts are negated)."""
        if item is None:
            return _number_key(_INFINITY)

        def moment(value: float | None) -> float:
            return value if value is not None else 0.0

        if sort in (CollectionSort.custom, CollectionSort.alpha):
            return _text_key(CollectionStore._alpha_key(item))
        if sort == CollectionSort.release:
            released = moment(item.released)
            if released == 0:
                return _number_key(float(item.year if item.year is not None else 9999) * 31_557_600 - 62_135_596_800)
            return _number_key(released)
        if sort == CollectionSort.added:
            return _number_key(-moment(item.date_added))
        if sort == CollectionSort.updated:
            return _number_key(-moment(item.released if item.released is not None else item.date_added))
        if sort == CollectionSort.watched:
            return _number_key(-moment(item.last_played))
        if sort == CollectionSort.favorited:
            return _number_key(-moment(item.favorited_at))
        if sort == CollectionSort.rating:
            return _number_key(-(item.score if item.score is not None else 0.0))
        return _number_key(item.runtime_minutes if item.runtime_minutes is not None else 0.0)

    @staticmethod
    def _alpha_key(item: RuleItem) -> str:
        if item.kind == "episode":
            # SWIFT-PARITY: `String(format: " %03d%03d")` reads each Int as a 32-bit C int; numbers past 2^31 would
            # print truncated there.
            return (item.series_sort_title or "") + " %03d%03d" % (item.season or 0, item.episode or 0)
        return item.sort_title

    def _entry_key(self, entry: CollectionEntry, sort: CollectionSort, index: RuleIndex) -> tuple[int, Any]:
        """Entry-level keys; shows and groups sort by their episodes or videos (earliest release, newest addition,
        total length)."""
        kind = _kind_value(entry.kind)
        if kind in ("series", "videoGroup"):
            if sort in (CollectionSort.alpha, CollectionSort.custom):
                if kind == "series":
                    show = index.item(entry.refID)
                    if show is not None:
                        return _text_key(show.sort_title)
                return _text_key(swift_lower(self._title(entry, index) or ""))
            leaves = self._candidates(entry, index)
            if sort == CollectionSort.duration:
                total = 0.0
                for leaf in leaves:
                    total += leaf.runtime_minutes if leaf.runtime_minutes is not None else 0.0
                return _number_key(total)
            if kind == "series" and sort in (CollectionSort.rating, CollectionSort.watched, CollectionSort.favorited):
                show = index.item(entry.refID)
                if show is not None:
                    return CollectionStore._key(show, sort)
            keys = [CollectionStore._key(leaf, sort) for leaf in leaves]
            return min(keys) if keys else _number_key(_INFINITY)
        return CollectionStore._key(index.item(entry.refID), sort)

    @staticmethod
    def _sort_key(text: str) -> str:
        lower = swift_lower(text)
        for article in ("the ", "a ", "an "):
            if lower.startswith(article):
                lower = lower[len(article):]
                break
        return lower

    # MARK: Describing

    @staticmethod
    def display_title(item: RuleItem) -> str:
        return (item.series_title if item.series_title is not None else item.title) if item.kind == "episode" \
            else item.title

    @staticmethod
    def play_subtitle(item: RuleItem) -> str:
        if item.kind == "episode":
            code = (f"S{item.season}" if item.season is not None else "") + \
                (f"E{item.episode}" if item.episode is not None else "")
            return " · ".join(part for part in (code or None, item.title) if part is not None)
        if item.kind == "video":
            return item.folders[0] if item.folders else "Video"
        parts = [str(item.year) if item.year is not None else None, ", ".join(item.genres[:2])]
        return " · ".join(part for part in parts if part)

    def _describe(self, resolved: ResolvedEntry, index: RuleIndex) -> CollectionItemInfo:
        entry = resolved.entry
        kind = _kind_value(entry.kind)
        live = resolved.hand and kind in ("series", "videoGroup")
        if kind == "videoGroup":
            try:
                rows = self.db.query("SELECT name, missing FROM video_groups WHERE id = ?", entry.refID)
                row = rows[0] if rows else None
            except Exception:  # noqa: BLE001 - Swift `try?`
                row = None
            videos = index.videos_by_group.get(entry.refID, [])
            status = "missing" if row is None or row.bool("missing") is True else "empty" if not videos else "ok"
            name = row.string("name") if row is not None else None
            return CollectionItemInfo(
                kind=entry.kind, refID=entry.refID, title=name if name is not None else "Removed group",
                subtitle="Video group", imageURL=f"/api/images/items/{videos[0]}" if videos else None,
                hand=resolved.hand, rule=resolved.rule, live=live, liveCount=len(videos), status=status)
        item = index.item(entry.refID)
        if item is None:
            return CollectionItemInfo(kind=entry.kind, refID=entry.refID, title="Removed item", subtitle=None,
                                      imageURL=None, hand=resolved.hand, rule=resolved.rule, live=False, liveCount=None,
                                      status="missing")
        episodes = len(index.episodes_by_series.get(item.id, [])) if item.kind == "series" else None
        if item.kind == "episode":
            play_subtitle = CollectionStore.play_subtitle(item)
            subtitle = item.series_title if not play_subtitle else (item.series_title or "") + " · " + play_subtitle
        elif item.kind == "series":
            subtitle = "1 episode" if episodes == 1 else f"{episodes or 0} episodes"
        elif item.kind == "video":
            subtitle = item.folders[0] if item.folders else None
        else:
            subtitle = str(item.year) if item.year is not None else None
        playable = (episodes or 0) > 0 if item.kind == "series" else item.playable
        return CollectionItemInfo(kind=entry.kind, refID=entry.refID, title=item.title, subtitle=subtitle,
                                  imageURL=f"/api/images/items/{item.id}", hand=resolved.hand, rule=resolved.rule,
                                  live=live, liveCount=episodes, status="ok" if playable else "empty")

    # MARK: Writing

    def validate(self, draft: CollectionDraft, keep_retired: bool = False) -> CollectionDraft:
        """`keep_retired` accepts retired settings that match the saved collection unchanged (a rename, new
        artwork). Raises `ChannelValidationError`."""
        from primetime.channels.channel_store import ChannelValidationError

        draft = copy.copy(draft)
        draft.title = trim_whitespace(draft.title)
        if not draft.title or character_count(draft.title) > 80:
            raise ChannelValidationError("A collection needs a name of up to 80 characters.")
        draft.sortName = trim_whitespace(draft.sortName) if draft.sortName is not None else None
        if draft.sortName == "":
            draft.sortName = None
        if draft.direction not in ("forward", "reverse") or draft.playback not in ("order", "browse"):
            raise ChannelValidationError("Unknown collection order or playback choice.")
        allowed = {"movie", "series", "episode", "video", "videoGroup"}
        if not all(_kind_value(entry.kind) in allowed for entry in draft.entries):
            raise ChannelValidationError("Collections hold movies, shows, episodes, videos and video groups.")
        if len(draft.entries) > 5000:
            raise ChannelValidationError("Too many items.")
        if draft.rule is not None:
            try:
                RuleExpression.node(draft.rule, allow_retired=keep_retired)
            except RuleSyntaxError as error:
                raise ChannelValidationError(f"Smart Rule: {error.message}") from None
        if not keep_retired and draft.retired_reasons:
            raise ChannelValidationError(RetiredRules.saveMessage)
        url = trim_whitespaces(draft.imageURL) if draft.imageURL is not None else None
        if url:
            components = URLComponents.parse(url)
            if components is None or swift_lower(components.scheme or "") not in ("http", "https") \
                    or components.host is None:
                raise ChannelValidationError("The image URL must be an http or https address.")
            draft.imageURL = url
        else:
            draft.imageURL = None
        return draft

    def create(self, draft: CollectionDraft, now: str) -> int:
        draft = self.validate(draft)
        collection_id = self.db.insert("INSERT INTO collections (title, created_at, updated_at) VALUES (?, ?, ?)",
                                       draft.title, now, now)
        self._write(collection_id, draft, now)
        return collection_id

    def update(self, id: int, draft: CollectionDraft, now: str) -> None:  # noqa: A002 - Swift label
        from primetime.channels.channel_store import ChannelValidationError

        saved = self.draft(id)
        if saved is None:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        # Retired settings may stay only exactly as saved; the captured result belongs to that configuration.
        unchanged = bool(draft.retired_reasons) and bool(saved.retired_reasons) \
            and RetiredRules.fingerprint(collection=draft) == RetiredRules.fingerprint(collection=saved)
        if draft.retired_reasons and not unchanged:
            raise ChannelValidationError(RetiredRules.saveMessage + " Until then this collection keeps its items and "
                                         "order; only its name, artwork and playback settings can change.")
        self._write(id, self.validate(draft, keep_retired=unchanged), now)
        if not unchanged:
            RetiredRules.remove_collection(id, self.db)

    def _write(self, id: int, draft: CollectionDraft, now: str) -> None:  # noqa: A002
        rule = swiftjson.encode(draft.rule, sorted_keys=True) if draft.rule is not None else None
        types = swiftjson.encode(draft.ruleTypes, sorted_keys=True)
        self.db.run("""\
UPDATE collections SET title = ?, sort_name = ?, rule = ?, rule_types = ?, sort_by = ?, direction = ?, playback = ?,
  image_url = ?, updated_at = ? WHERE id = ?""", draft.title, draft.sortName, rule, types, draft.sortBy.value,
                    draft.direction, draft.playback, draft.imageURL, now, id)
        self.db.run("DELETE FROM collection_entries WHERE collection_id = ?", id)
        for position, entry in enumerate(draft.entries):
            self.db.run("INSERT INTO collection_entries (collection_id, position, kind, ref_id) VALUES (?, ?, ?, ?)",
                        id, position, _kind_value(entry.kind), entry.refID)

    def delete(self, id: int) -> list[int]:  # noqa: A002 - Swift label
        """Deletes the collection and takes it off any channel that used it; returns those channels' IDs."""
        from primetime.channels.channel_store import ChannelStore

        channels = [channel.id for channel in self.used_by(_entry_kind("pcollection"), id)]
        self.db.run("DELETE FROM collections WHERE id = ?", id)
        RetiredRules.remove_collection(id, self.db)
        for channel in channels:
            store = ChannelStore(self.db)
            entries = [entry for entry in store.entries(channel)
                       if not (_kind_value(entry.kind) == "pcollection" and entry.refID == id)]
            ChannelStore(self.db).replace_entries(channel, entries)
        return channels

    def image_file(self, id: int) -> str | None:  # noqa: A002 - Swift label
        rows = self.db.query("SELECT image_file FROM collections WHERE id = ?", id)
        return rows[0].string("image_file") if rows else None

    def set_image_file(self, id: int, file: str | None, now: str) -> None:  # noqa: A002 - Swift label
        self.db.run("UPDATE collections SET image_file = ?, updated_at = ? WHERE id = ?", file, now, id)


def _kind_value(kind: Any) -> Any:
    return getattr(kind, "value", kind)


def _entry_kind(raw: str) -> Any:
    """`EntryKind(rawValue:)`, or None."""
    try:
        return program_list.EntryKind(raw)
    except ValueError:
        return None


def _decoded(tp: Any, text: str | None) -> Any:
    if text is None:
        return None
    try:
        return swiftjson.decode(tp, swiftjson.loads(text))
    except swiftjson.DecodeError:
        return None


# Cross-area module, imported last so a circular import finds this module's names defined. The `EntryKind`
# annotations above resolve through it when first decoded.
from primetime.programming import program_list  # noqa: E402
