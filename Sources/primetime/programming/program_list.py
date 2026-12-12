"""Port of `Programming/ProgramList.swift`: channel entries, program candidates and the order modes.

Rule and PrimeTime collection entries use the rules agent's modules (`primetime.rules`, `primetime.collections`);
they are imported when such an entry is first expanded or decoded.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.core.channels import OrderMode
from primetime.core.logos import swift_lowercased
from primetime.swiftjson import DecodeError
from primetime.util import swift_int, trim_whitespace

if TYPE_CHECKING:
    from primetime.database.sqlite import Database, Row


class EntryKind(StrEnum):
    """What a channel entry points at in the library cache. `collection` is a Jellyfin collection,
    `primeCollection` a PrimeTime one; a `rule` entry carries its own Smart Rule."""

    movie = "movie"
    series = "series"
    episode = "episode"
    video = "video"
    videoGroup = "videoGroup"
    collection = "collection"
    primeCollection = "pcollection"
    rule = "rule"


def _smart_rule_type() -> Any:
    from primetime.rules.smart_rule import SmartRule
    return SmartRule


def _rule_item_type() -> Any:
    from primetime.rules.smart_rule import RuleItemType
    return RuleItemType


def _decode_key(value: dict[str, Any], key: str, cls: Any, required: bool) -> Any:
    if key not in value:
        if required:
            raise DecodeError.key_not_found(key)
        return None
    item = value[key]
    if item is None and not required:
        return None
    try:
        return swiftjson.decode(cls, item)
    except DecodeError as error:
        error.path.insert(0, key)
        raise


@dataclass
class ChannelEntry:
    kind: EntryKind
    refID: int
    rule: Any = None  # SmartRule | None
    #: The item types a rule entry looks at (all four by default).
    ruleTypes: list[Any] | None = None  # [RuleItemType] | None

    @classmethod
    def from_json(cls, value: Any) -> ChannelEntry:
        """Synthesized `Decodable`, with the Smart Rule types imported only when an entry carries them."""
        if type(value) is not dict:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Dictionary<String, Any>")
        kind = _decode_key(value, "kind", EntryKind, True)
        ref_id = _decode_key(value, "refID", int, True)
        rule = _decode_key(value, "rule", _smart_rule_type(), False) if value.get("rule") is not None else None
        types = (_decode_key(value, "ruleTypes", list[_rule_item_type()], False)
                 if value.get("ruleTypes") is not None else None)
        return cls(kind=kind, refID=ref_id, rule=rule, ruleTypes=types)


@dataclass
class ProgramCandidate:
    """One playable item, with what the order modes sort by."""

    item_id: int
    #: Seconds.
    duration: int
    #: Items sharing a key form one "show": a series' episodes, a video group's videos. Movies stand alone.
    show_key: str
    season: int | None
    #: Episode number, or the position within a video group.
    episode: int | None
    #: Sortable release key: premiere date, else year, else date added.
    release: str
    #: A collection followed in its own order: its items stay together as one unit (Random shuffles units).
    block: str | None = None
    part_key: str | None = None
    part_number: int | None = None


def _attr(obj: Any, *names: str) -> Any:
    """Reads a property another agent's port may spell in Swift (camelCase) or snake_case."""
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    raise AttributeError(names[0])


def _library_sql() -> Any:
    try:
        from primetime.library.library_sql import LibrarySQL
        return LibrarySQL
    except ImportError:
        return None


def schedulable(table_alias: str = "") -> str:
    """Swift `LibrarySQL.schedulable(_:)` (Library/LibrarySQL.swift)."""
    sql = _library_sql()
    if sql is not None:
        return sql.schedulable(table_alias)
    field = table_alias + "." if table_alias else ""
    return (f"{field}kind IN ('movie', 'episode', 'video') AND {field}missing = 0\n"
            f"AND {field}problems IN ('', 'faststart') AND COALESCE({field}runtime_ticks, 0) >= 10000000")


def first_video_sql() -> str:
    """Swift `LibrarySQL.firstVideo`."""
    sql = _library_sql()
    if sql is not None:
        for name in ("firstVideo", "first_video", "FIRST_VIDEO"):
            value = getattr(sql, name, None)
            if isinstance(value, str):
                return value
    return ("(SELECT f.id FROM items f WHERE f.id IN (SELECT item_id FROM video_group_members WHERE group_id = g.id) "
            "AND f.missing = 0 ORDER BY f.group_order LIMIT 1) AS first_video")


def like_escaped(text: str) -> str:
    """Swift `LibraryQueries.likeEscaped(_:)`."""
    try:
        from primetime.library.library_queries import LibraryQueries
        escape = getattr(LibraryQueries, "like_escaped", None)
        if escape is not None:
            return escape(text)
    except ImportError:
        pass
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ExpansionContext:
    """Shared state for expanding several channels: the rule index is loaded once, when a rule or a PrimeTime
    collection first needs it."""

    def __init__(self, db: Database):
        self.db = db
        self._cached: Any = None
        self._cached_playable: list[Row] | None = None
        #: Entries met so far that use retired settings with no saved result. Their channel keeps its airings.
        self.unrepaired = 0

    def index(self) -> Any:
        if self._cached is not None:
            return self._cached
        from primetime.rules.rule_engine import RuleIndex
        self._cached = RuleIndex.load(self.db)
        return self._cached

    def playable_rows(self) -> list[Row]:
        if self._cached_playable is not None:
            return self._cached_playable
        rows = self.db.query("SELECT * FROM items WHERE kind IN ('video','movie','episode') AND "
                             f"{ProgramList.playable()} ORDER BY path COLLATE NOCASE, id")
        self._cached_playable = rows
        return rows

    def mark_unrepaired(self) -> None:
        self.unrepaired += 1


# ICU `\s` (Unicode White_Space) and `$` (end, or before a final line terminator), spelled out for `re`.
_WS = "[\t\n\u000b\u000c\r \u0085   -     　]"
_END = r"(?=(?:\r\n|[\n\u000b\u000c\r\u0085  ])?\Z)"
_MULTIPART = re.compile(rf"{_WS}*[\(\[\-:]?{_WS}*part{_WS}+(\d+){_WS}*[\)\]]?{_WS}*{_END}", re.IGNORECASE)


def _swift_string_key(value: str) -> str:
    """Sort key for Swift `String` `<`: Unicode scalar order of the NFC form."""
    return value if value.isascii() else unicodedata.normalize("NFC", value)


class ProgramList:
    @staticmethod
    def playable() -> str:
        """Swift `ProgramList.playable`: present, eligible media with a known runtime. Slow-to-start files stay on
        channels."""
        return schedulable()

    @staticmethod
    def expand(entries: list[ChannelEntry], db: Database, follow_collection_order: bool = True,
               context: ExpansionContext | None = None) -> list[ProgramCandidate]:
        """Expands entries into candidates in their natural order, dropping duplicates (first one wins). With
        `follow_collection_order`, each collection plays in its own order as one block."""
        context = context or ExpansionContext(db)
        playable = ProgramList.playable()
        result: list[ProgramCandidate] = []
        seen: set[int] = set()

        def add(rows: list[Row], block: str | None = None) -> None:
            position = 0
            for row in rows:
                candidate = ProgramList.candidate(row)
                if candidate is None or candidate.item_id in seen:
                    continue
                seen.add(candidate.item_id)
                if block is not None:
                    position += 1
                    candidate.show_key = block
                    candidate.block = block
                    candidate.season = None
                    candidate.episode = position
                result.append(candidate)

        def rows_for(ids: list[int]) -> list[Row]:
            if not ids:
                return []
            by_id: dict[int, Row] = {}
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                for row in db.query(f"SELECT * FROM items WHERE id IN ({placeholders}) AND {playable}", *chunk):
                    by_id[row.int("id")] = row  # type: ignore[index]
            return [by_id[item] for item in ids if item in by_id]

        for entry in entries:
            kind = entry.kind
            if kind in (EntryKind.movie, EntryKind.episode, EntryKind.video):
                add(db.query(f"SELECT * FROM items WHERE id = ? AND kind = ? AND {playable}", entry.refID,
                             kind.value))
            elif kind == EntryKind.series:
                add(ProgramList._episodes(entry.refID, db))
            elif kind == EntryKind.videoGroup:
                add(db.query("SELECT * FROM items WHERE id IN (SELECT item_id FROM video_group_members WHERE "
                             f"group_id = ?) AND kind = 'video' AND {playable} ORDER BY group_order", entry.refID))
            elif kind == EntryKind.collection:
                members = db.query("""
                    SELECT i.id, i.kind FROM provider_collection_items c JOIN items i ON i.id = c.item_id
                    WHERE c.collection_id = ? ORDER BY c.position
                    """, entry.refID)
                member_rows: list[Row] = []
                for member in members:
                    if member.string("kind") == "series":
                        member_rows += ProgramList._episodes(member.int("id"), db)  # type: ignore[arg-type]
                    else:
                        member_rows += db.query(f"SELECT * FROM items WHERE id = ? AND {playable}", member.int("id"))
                add(member_rows, block=f"jcollection:{entry.refID}" if follow_collection_order else None)
            elif kind == EntryKind.primeCollection:
                from primetime.collections.collection_store import CollectionStore
                store = CollectionStore(db)
                draft = store.draft(entry.refID)
                if draft is None:
                    continue
                legacy = getattr(draft, "legacy", None)
                if legacy is not None and getattr(legacy, "snapshot", None) is None:
                    context.mark_unrepaired()
                play = store.play(draft, index=context.index())
                add(rows_for(list(_attr(play, "itemIDs", "item_ids"))),
                    block=f"collection:{entry.refID}" if follow_collection_order else None)
            elif kind == EntryKind.rule:
                from primetime.rules.rule_expression import RuleExpression
                if entry.rule is not None and RuleExpression.uses_retired_terms(entry.rule):
                    # The captured result in its captured order; a retired rule is never evaluated, even in part.
                    from primetime.rules.retired_rules import RetiredRules
                    snapshot = RetiredRules.rule_entry(entry, db).snapshot
                    if snapshot is not None:
                        add(rows_for(list(_attr(snapshot, "itemIDs", "item_ids"))))
                    else:
                        context.mark_unrepaired()
                    continue
                if entry.rule is None:
                    continue
                from primetime.rules.rule_expression import RuleSyntaxError
                try:
                    node = RuleExpression.node(entry.rule)
                except RuleSyntaxError:  # Swift `try?`
                    node = None
                if node is None:
                    continue
                index = context.index()
                types = entry.ruleTypes if entry.ruleTypes is not None else ProgramList._channel_default_types()
                matches = index.evaluate(node, types=types)
                add(rows_for([leaf for match in matches for leaf in index.leaves(match)]))
        return result

    @staticmethod
    def _channel_default_types() -> list[Any]:
        """Swift `RuleItemType.channelDefault`."""
        rule_item_type = _rule_item_type()
        return [rule_item_type(value) for value in ("movie", "show", "episode", "video")]

    @staticmethod
    def _episodes(series: int, db: Database) -> list[Row]:
        return db.query(f"""
            SELECT * FROM items WHERE series_id = ? AND kind = 'episode' AND {ProgramList.playable()}
            ORDER BY COALESCE(season_number, 9999), COALESCE(episode_number, 9999), premiere_date, sort_title
            """, series)

    @staticmethod
    def candidate(row: Row) -> ProgramCandidate | None:
        item_id = row.int("id")
        ticks = row.int64("runtime_ticks")
        if item_id is None or ticks is None or ticks <= 0:
            return None
        kind = row.string("kind")
        episode = row.int("episode_number")
        series = row.int("series_id")
        group = row.int("video_group_id")
        if kind == "episode" and series is not None:
            show_key = f"series:{series}"
        elif kind == "video" and group is not None:
            show_key = f"group:{group}"
            order = row.int("group_order")
            episode = order + 1 if order is not None else None
        else:
            show_key = f"item:{item_id}"
        year = row.int("year")
        release = row.string("premiere_date")
        if release is None:
            release = f"{year:04d}-01-01" if year is not None else (row.string("date_added") or "~")
        part = ProgramList.multipart(row.string("title") or "") if kind == "episode" else None
        season_number = row.int("season_number")
        return ProgramCandidate(
            item_id=item_id, duration=(ticks + 5_000_000) // 10_000_000, show_key=show_key,
            season=season_number if kind == "episode" else None, episode=episode, release=release,
            part_key=f"{show_key}:{season_number if season_number is not None else 0}:{part[0]}" if part else None,
            part_number=part[1] if part else None)

    @staticmethod
    def multipart(title: str) -> tuple[str, int] | None:
        match = _MULTIPART.search(title)
        if match is None:
            return None
        number = swift_int(match.group(1))
        if number is None:
            return None
        base = swift_lowercased(trim_whitespace(title[:match.start()]))
        return None if base == "" else (base, number)

    @staticmethod
    def play_units(candidates: list[ProgramCandidate], keep_parts: bool) -> list[list[ProgramCandidate]]:
        """Collections remain units; related episode parts form units even when the source is shuffled."""
        if not keep_parts:
            return ProgramList.units(candidates)
        result: list[list[ProgramCandidate]] = []
        seen: set[int] = set()
        for unit in ProgramList.units(candidates):
            if not unit or unit[0].item_id in seen:
                continue
            first = unit[0]
            if first.block is None and first.part_key is not None:
                key = first.part_key
                group = sorted((c for c in candidates if c.block is None and c.part_key == key),
                               key=lambda c: (c.part_number if c.part_number is not None else 0, c.item_id))
            else:
                group = unit
            result.append(group)
            seen.update(c.item_id for c in group)
        return result

    @staticmethod
    def order(candidates: list[ProgramCandidate], mode: OrderMode) -> list[ProgramCandidate]:
        """Orders candidates for a mode. Random returns the natural order; the builder shuffles it per day."""
        if mode in (OrderMode.custom, OrderMode.random):
            return list(candidates)
        if mode == OrderMode.releaseDate:
            # A followed collection sorts as one unit, by its earliest release.
            units = ProgramList.units(candidates)
            keyed = []
            for offset, unit in enumerate(units):
                earliest = min((c.release for c in unit), key=_swift_string_key, default="~")
                keyed.append(((_swift_string_key(earliest), offset), unit))
            keyed.sort(key=lambda pair: pair[0])
            return [c for _, unit in keyed for c in unit]
        if mode == OrderMode.show:
            return [c for group in ProgramList.show_groups(candidates) for c in group]
        if mode == OrderMode.season:
            # Chunk each show by season; non-episodes (a video group, a movie) are one chunk.
            queues = []
            for group in ProgramList.show_groups(candidates):
                chunks: list[list[ProgramCandidate]] = []
                for item in group:
                    if chunks and chunks[-1][-1].season == item.season:
                        chunks[-1].append(item)
                    else:
                        chunks.append([item])
                queues.append(chunks)
            return ProgramList._round_robin(queues)
        if mode == OrderMode.miniMarathon:
            return ProgramList._round_robin([[group[i:i + 3] for i in range(0, len(group), 3)]
                                             for group in ProgramList.show_groups(candidates)])
        # seasonEpisode: interleave shows by (season, episode); a video group's videos count as season 1, a movie
        # as 1x1.
        show_order: dict[str, int] = {}
        for offset, group in enumerate(ProgramList.show_groups(candidates)):
            show_order.setdefault(group[0].show_key, offset)
        positions: dict[str, int] = {}
        keyed_items = []
        for item in candidates:
            positions[item.show_key] = positions.get(item.show_key, 0) + 1
            key = (item.season if item.season is not None else 1,
                   item.episode if item.episode is not None else positions[item.show_key],
                   show_order.get(item.show_key, 0))
            keyed_items.append((key, item))
        keyed_items.sort(key=lambda pair: pair[0])
        return [item for _, item in keyed_items]

    @staticmethod
    def units(candidates: list[ProgramCandidate]) -> list[list[ProgramCandidate]]:
        """Consecutive candidates of one block form a unit; everything else is a unit of one."""
        units: list[list[ProgramCandidate]] = []
        for item in candidates:
            if item.block is not None and units and units[-1][-1].block == item.block:
                units[-1].append(item)
            else:
                units.append([item])
        return units

    @staticmethod
    def show_groups(candidates: list[ProgramCandidate]) -> list[list[ProgramCandidate]]:
        """Candidates grouped by show in first-appearance order; episodes sorted by season and episode."""
        order: list[str] = []
        groups: dict[str, list[tuple[int, ProgramCandidate]]] = {}
        for index, item in enumerate(candidates):
            if item.show_key not in groups:
                order.append(item.show_key)
                groups[item.show_key] = []
            groups[item.show_key].append((index, item))
        result = []
        for key in order:
            members = groups[key]
            if key.startswith("series:"):
                members = sorted(members, key=lambda pair: (pair[1].season if pair[1].season is not None else 9999,
                                                            pair[1].episode if pair[1].episode is not None else 9999,
                                                            pair[0]))
            result.append([item for _, item in members])
        return result

    @staticmethod
    def _round_robin(queues: list[list[list[ProgramCandidate]]]) -> list[ProgramCandidate]:
        result: list[ProgramCandidate] = []
        round_index = 0
        while any(round_index < len(queue) for queue in queues):
            for queue in queues:
                if round_index < len(queue):
                    result += queue[round_index]
            round_index += 1
        return result


def copy_candidate(candidate: ProgramCandidate) -> ProgramCandidate:
    """A value copy (Swift structs are copied on assignment)."""
    return replace(candidate)
