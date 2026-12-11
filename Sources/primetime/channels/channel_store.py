"""Port of `Channels/ChannelStore.swift`: channel drafts, validation, storage, groups and renumbering."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.core.channels import ChannelGroupInfo, ChannelSummary, OrderMode
from primetime.core.logos import character_count, stable_hash
from primetime.programming.channel_programming import ChannelProgramming, trim_whitespaces
from primetime.programming.program_list import ChannelEntry, EntryKind, ExpansionContext, ProgramList, first_video_sql
from primetime.programming.seeded_random import daily_seed
from primetime.swiftjson import DecodeError, json_field
from primetime.util import URLComponents, trim_whitespace
from primetime.web import HTTPError

if TYPE_CHECKING:
    from primetime.database.sqlite import Database, Row


class ChannelValidationError(Exception):
    """Swift `ChannelValidationError`: a message for a 400 response."""

    def __init__(self, description: str):
        super().__init__(description)
        self.description = description

    def __str__(self) -> str:
        return self.description


def _optional(value: dict[str, Any], key: str, cls: Any, default: Any) -> Any:
    item = value.get(key)
    if item is None:
        return default
    try:
        return swiftjson.decode(cls, item)
    except DecodeError as error:
        error.path.insert(0, key)
        raise


@dataclass
class ChannelDraft:
    """The body of a channel create or save. Edits stay a draft in the admin until they're sent."""

    name: str
    number: int | None = None
    logoURL: str | None = None
    favorite: bool = False
    orderMode: OrderMode = OrderMode.custom
    groupIDs: list[int] = field(default_factory=list)
    entries: list[ChannelEntry] = field(default_factory=list)
    #: Each collection plays in its own order as one block (on by default).
    followCollectionOrder: bool = True
    programming: ChannelProgramming = field(default_factory=ChannelProgramming)

    @classmethod
    def from_json(cls, value: Any) -> ChannelDraft:
        """Only the name is required; everything else has a default."""
        if type(value) is not dict:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Dictionary<String, Any>")
        if "name" not in value:
            raise DecodeError.key_not_found("name")
        try:
            name = swiftjson.decode(str, value["name"])
        except DecodeError as error:
            error.path.insert(0, "name")
            raise
        return cls(name=name,
                   number=_optional(value, "number", int, None),
                   logoURL=_optional(value, "logoURL", str, None),
                   favorite=_optional(value, "favorite", bool, False),
                   orderMode=_optional(value, "orderMode", OrderMode, OrderMode.custom),
                   groupIDs=_optional(value, "groupIDs", list[int], []),
                   entries=_optional(value, "entries", list[ChannelEntry], []),
                   followCollectionOrder=_optional(value, "followCollectionOrder", bool, True),
                   programming=_optional(value, "programming", ChannelProgramming, ChannelProgramming()))


@dataclass
class EntryInfo:
    kind: EntryKind
    refID: int
    rule: Any
    ruleTypes: list[Any] | None
    title: str
    subtitle: str | None
    imageURL: str | None
    #: Playable items it contributes.
    playableCount: int
    #: ok, empty (nothing playable) or missing (gone from the library)
    status: str
    #: Set when the entry, or the PrimeTime collection it names, uses a removed Watched filter or Date Watched sort.
    retired: Any = None
    #: The retired status's message for a rule entry, shown as the rule's problem.
    ruleError: str | None = None


@dataclass
class ChannelDetail:
    channel: ChannelSummary
    #: The linked logo URL, if one is set (an uploaded logo wins).
    customLogoURL: str | None
    hasUploadedLogo: bool
    entries: list[EntryInfo]
    followCollectionOrder: bool
    #: Today's shuffle seed, for Random channels.
    randomSeed: str | None
    programming: ChannelProgramming


@dataclass
class RenumberChange:
    """Swift `ChannelStore.RenumberChange`."""

    channelID: int
    name: str
    #: Swift `from` (a Python keyword); encoded and decoded as "from".
    from_: int = json_field("from")
    to: int
    #: The other channel already using `to`, if any.
    conflict: str | None = None


def _swift_set(values: list[int]) -> list[int]:
    return sorted(set(values))


class ChannelStore:
    max_number = 999
    RenumberChange = RenumberChange

    def __init__(self, db: Database):
        self.db = db

    # MARK: Reading

    _SUMMARY_SQL = """
            SELECT c.*, (SELECT COUNT(*) FROM channel_entries e WHERE e.channel_id = c.id) AS entry_count
            FROM channels c ORDER BY number
            """

    def summaries(self) -> list[ChannelSummary]:
        group_ids: dict[int, list[int]] = {}
        for row in self.db.query("SELECT channel_id, group_id FROM channel_group_members ORDER BY group_id"):
            group_ids.setdefault(row.int("channel_id"), []).append(row.int("group_id"))  # type: ignore[arg-type]
        return [self._summary(row, group_ids.get(row.int("id"), [])) for row in self.db.query(self._SUMMARY_SQL)]

    def summary(self, id: int) -> ChannelSummary | None:  # noqa: A002 - Swift label
        return next((summary for summary in self.summaries() if summary.id == id), None)

    def _summary(self, row: Row, groups: list[int]) -> ChannelSummary:
        channel_id = row.int("id")
        file = row.string("logo_file")
        url = row.string("logo_url")
        if file is not None:
            logo = f"/api/channels/{channel_id}/logo?v={stable_hash(file + (row.string('updated_at') or '')) % 1_000_000}"
        elif url is not None and url != "":
            logo = url
        else:
            logo = f"/api/channels/{channel_id}/logo"
        mode = row.string("order_mode") or ""
        return ChannelSummary(id=channel_id, number=row.int("number"), name=row.string("name"),  # type: ignore[arg-type]
                              logoURL=logo, favorite=row.bool("favorite") or False, groupIDs=groups,
                              orderMode=OrderMode(mode) if mode in OrderMode._value2member_map_ else OrderMode.custom,
                              entryCount=row.int("entry_count") or 0)

    def entries(self, channel_id: int) -> list[ChannelEntry]:
        result = []
        for row in self.db.query("SELECT kind, ref_id, rule, rule_types FROM channel_entries WHERE channel_id = ? "
                                 "ORDER BY position", channel_id):
            kind = row.string("kind") or ""
            if kind not in EntryKind._value2member_map_:
                continue
            result.append(ChannelEntry(kind=EntryKind(kind), refID=row.int("ref_id"),  # type: ignore[arg-type]
                                       rule=_try_decode_rule(row.string("rule")),
                                       ruleTypes=_try_decode_rule_types(row.string("rule_types"))))
        return result

    def follows_collection_order(self, channel_id: int) -> bool:
        rows = self.db.query("SELECT follow_collection_order FROM channels WHERE id = ?", channel_id)
        value = rows[0].bool("follow_collection_order") if rows else None
        return True if value is None else value

    def detail(self, id: int, seed_day: str | None) -> ChannelDetail | None:  # noqa: A002
        rows = self.db.query("""
            SELECT c.*, (SELECT COUNT(*) FROM channel_entries e WHERE e.channel_id = c.id) AS entry_count
            FROM channels c WHERE id = ?
            """, id)
        if not rows:
            return None
        row = rows[0]
        groups = [g for g in (r.int("group_id") for r in self.db.query(
            "SELECT group_id FROM channel_group_members WHERE channel_id = ? ORDER BY group_id", id)) if g is not None]
        channel = self._summary(row, groups)
        context = ExpansionContext(self.db)
        follow = row.bool("follow_collection_order")
        follow = True if follow is None else follow
        return ChannelDetail(
            channel=channel, customLogoURL=row.string("logo_url"), hasUploadedLogo=row.string("logo_file") is not None,
            entries=[self.describe(entry, follow=follow, context=context) for entry in self.entries(id)],
            followCollectionOrder=follow,
            randomSeed=(format(daily_seed(id, seed_day), "x") if channel.orderMode == OrderMode.random
                        and seed_day is not None else None),
            programming=self._programming(row))

    def _programming(self, row: Row) -> ChannelProgramming:
        return swiftjson.decode(ChannelProgramming, swiftjson.loads((row.string("programming") or "{}").encode()))

    def describe(self, entry: ChannelEntry, follow: bool = True, context: ExpansionContext | None = None) -> EntryInfo:
        """Title, artwork and status for an entry, as the editor shows it."""
        playable = len(ProgramList.expand([entry], self.db, follow_collection_order=follow, context=context))
        retired = _retired_status(entry, self.db)

        def info(title: str, subtitle: str | None, image: int | None, missing: bool) -> EntryInfo:
            return EntryInfo(kind=entry.kind, refID=entry.refID, rule=entry.rule, ruleTypes=entry.ruleTypes,
                             title=title, subtitle=subtitle,
                             imageURL=f"/api/images/items/{image}" if image is not None else None,
                             playableCount=playable,
                             status="missing" if missing else "empty" if playable == 0 else "ok", retired=retired,
                             ruleError=retired.message if entry.kind == EntryKind.rule and retired is not None
                             else None)

        kind = entry.kind
        if kind in (EntryKind.movie, EntryKind.series, EntryKind.episode, EntryKind.video):
            rows = self.db.query("""
                SELECT i.id, i.title, i.year, i.missing, i.season_number, i.episode_number, s.title AS series_title,
                  (SELECT COUNT(*) FROM items e WHERE e.series_id = i.id AND e.kind = 'episode' AND e.missing = 0) AS episodes
                FROM items i LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ?
                """, entry.refID)
            if not rows:
                return info("Removed item", None, None, True)
            row = rows[0]
            subtitle: str | None
            if kind == EntryKind.movie:
                year = row.int("year")
                subtitle = str(year) if year is not None else None
            elif kind == EntryKind.series:
                episodes = row.int("episodes") or 0
                subtitle = "1 episode" if episodes == 1 else f"{episodes} episodes"
            elif kind == EntryKind.episode:
                code = episode_code(row.int("season_number"), row.int("episode_number"))
                subtitle = " · ".join(part for part in (row.string("series_title"), code or None) if part is not None)
            else:
                subtitle = None
            return info(row.string("title") or "", subtitle, row.int("id"), row.bool("missing") or False)
        if kind == EntryKind.videoGroup:
            rows = self.db.query(f"""
                SELECT g.name, g.missing, {first_video_sql()}
                FROM video_groups g WHERE g.id = ?
                """, entry.refID)
            if not rows:
                return info("Removed group", None, None, True)
            row = rows[0]
            return info(row.string("name") or "", f"{playable} videos", row.int("first_video"),
                        row.bool("missing") or False)
        if kind == EntryKind.collection:
            rows = self.db.query("SELECT title, missing FROM provider_collections WHERE id = ?", entry.refID)
            if not rows:
                return info("Removed collection", None, None, True)
            return info(rows[0].string("title") or "", f"Jellyfin collection · {playable} items", None,
                        rows[0].bool("missing") or False)
        if kind == EntryKind.primeCollection:
            rows = self.db.query("SELECT title FROM collections WHERE id = ?", entry.refID)
            if not rows:
                return info("Removed collection", None, None, True)
            return info(rows[0].string("title") or "", f"PrimeTime collection · {playable} items", None, False)
        from primetime.rules.rule_expression import RuleExpression
        return info("Smart Rule", RuleExpression.summary(entry.rule), None, False)

    def channels_using(self, kind: EntryKind, ref_id: int) -> list[str]:
        """Channels whose entries reference an item, group or collection (the library's "Used by")."""
        return [f"{row.int('number')} {row.string('name')}" for row in self.db.query("""
            SELECT DISTINCT c.number, c.name FROM channel_entries e JOIN channels c ON c.id = e.channel_id
            WHERE e.kind = ? AND e.ref_id = ? ORDER BY c.number
            """, EntryKind(kind).value, ref_id)]

    # MARK: Writing

    def next_free_number(self) -> int:
        used = {n for n in (row.int("number") for row in self.db.query("SELECT number FROM channels")) if n is not None}
        highest = max(used) if used else 100
        if not used:
            return 101
        if highest < self.max_number:
            return highest + 1
        free = next((n for n in range(1, self.max_number + 1) if n not in used), None)
        if free is None:
            raise ChannelValidationError("All channel numbers from 1 to 999 are in use.")
        return free

    def validate(self, draft: ChannelDraft, id: int | None) -> ChannelDraft:  # noqa: A002
        draft = _copy_draft(draft)
        draft.name = trim_whitespace(draft.name)
        if draft.name == "" or character_count(draft.name) > 80:
            raise ChannelValidationError("A channel needs a name of up to 80 characters.")
        number = draft.number if draft.number is not None else self.next_free_number()
        if not (1 <= number <= self.max_number):
            raise ChannelValidationError("Channel numbers run from 1 to 999.")
        others = self.db.query("SELECT id, name FROM channels WHERE number = ?", number)
        if others and others[0].int("id") != id:
            raise ChannelValidationError(f"Channel {number} is already {others[0].string('name') or 'in use'}.")
        draft.number = number
        url = trim_whitespaces(draft.logoURL) if draft.logoURL is not None else None
        if url:
            components = URLComponents.parse(url)
            if (components is None or (components.scheme or "").lower() not in ("http", "https")
                    or components.host is None):
                raise ChannelValidationError("The logo URL must be an http or https address.")
            draft.logoURL = url
        else:
            draft.logoURL = None
        groups = {g for g in (row.int("id") for row in self.db.query("SELECT id FROM channel_groups")) if g is not None}
        if not all(group in groups for group in draft.groupIDs):
            raise ChannelValidationError("One of the channel groups no longer exists.")
        draft.groupIDs = _swift_set(draft.groupIDs)
        if len(draft.entries) > 5000:
            raise ChannelValidationError("Too many entries.")
        # A saved rule entry that uses a removed Watched filter may stay unchanged; it plays its saved result.
        saved = self.entries(id) if id is not None else []
        for entry in draft.entries:
            if entry.kind != EntryKind.rule:
                continue
            if entry.rule is None:
                raise ChannelValidationError("A Smart Rule entry needs a rule.")
            from primetime.rules.retired_rules import RetiredRules
            from primetime.rules.rule_expression import RuleExpression, RuleSyntaxError
            keep = RetiredRules.uses_retired_terms(entry) and entry in saved
            try:
                node = RuleExpression.node(entry.rule, allow_retired=keep)
            except RuleSyntaxError as error:
                raise ChannelValidationError(f"Smart Rule: {error.message}") from None
            if node is None:
                raise ChannelValidationError("A Smart Rule needs at least one complete condition.")
        draft.programming.validate(draft.entries, draft.orderMode)
        return draft

    def create(self, draft: ChannelDraft, now: str) -> int:
        draft = self.validate(draft, None)
        self.db.run("""
            INSERT INTO channels (number, name, logo_url, order_mode, favorite, follow_collection_order, created_at, updated_at, programming)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, draft.number, draft.name, draft.logoURL, draft.orderMode.value, int(draft.favorite),
                    int(draft.followCollectionOrder), now, now, swiftjson.encode(draft.programming))
        channel_id = self.db.last_insert_row_id
        self._write_relations(channel_id, draft)
        return channel_id

    def update(self, id: int, draft: ChannelDraft, now: str) -> ChannelDraft:  # noqa: A002
        draft = self.validate(draft, id)
        changed = self.db.run("""
            UPDATE channels SET number = ?, name = ?, logo_url = ?, order_mode = ?, favorite = ?, follow_collection_order = ?,
              updated_at = ?, programming = ? WHERE id = ?
            """, draft.number, draft.name, draft.logoURL, draft.orderMode.value, int(draft.favorite),
                              int(draft.followCollectionOrder), now, swiftjson.encode(draft.programming), id)
        if changed != 1:
            raise HTTPError(HTTPStatus.NOT_FOUND)
        self._write_relations(id, draft)
        return draft

    def _write_relations(self, id: int, draft: ChannelDraft) -> None:  # noqa: A002
        self.replace_entries(id, draft.entries)
        self.db.run("DELETE FROM channel_group_members WHERE channel_id = ?", id)
        for group in draft.groupIDs:
            self.db.run("INSERT INTO channel_group_members (channel_id, group_id) VALUES (?, ?)", id, group)

    def replace_entries(self, channel_id: int, entries: list[ChannelEntry]) -> None:
        self.db.run("DELETE FROM channel_entries WHERE channel_id = ?", channel_id)
        for position, entry in enumerate(entries):
            rule = swiftjson.encode(entry.rule, sorted_keys=True) if entry.rule is not None else None
            types = swiftjson.encode(entry.ruleTypes, sorted_keys=True) if entry.ruleTypes is not None else None
            self.db.run("INSERT INTO channel_entries (channel_id, position, kind, ref_id, rule, rule_types) "
                        "VALUES (?, ?, ?, ?, ?, ?)", channel_id, position, EntryKind(entry.kind).value, entry.refID,
                        rule, types)

    def draft(self, id: int) -> ChannelDraft | None:  # noqa: A002
        rows = self.db.query("SELECT * FROM channels WHERE id = ?", id)
        if not rows:
            return None
        row = rows[0]
        groups = [g for g in (r.int("group_id") for r in self.db.query(
            "SELECT group_id FROM channel_group_members WHERE channel_id = ?", id)) if g is not None]
        mode = row.string("order_mode") or ""
        follow = row.bool("follow_collection_order")
        return ChannelDraft(name=row.string("name"), number=row.int("number"),  # type: ignore[arg-type]
                            logoURL=row.string("logo_url"), favorite=row.bool("favorite") or False,
                            orderMode=OrderMode(mode) if mode in OrderMode._value2member_map_ else OrderMode.custom,
                            groupIDs=groups, entries=self.entries(id),
                            followCollectionOrder=True if follow is None else follow,
                            programming=self._programming(row))

    def set_favorite(self, id: int, favorite: bool, now: str) -> bool:  # noqa: A002
        return self.db.run("UPDATE channels SET favorite = ?, updated_at = ? WHERE id = ?", int(favorite), now, id) == 1

    def set_logo_file(self, id: int, file: str | None, now: str) -> None:  # noqa: A002
        self.db.run("UPDATE channels SET logo_file = ?, updated_at = ? WHERE id = ?", file, now, id)

    def logo_file(self, id: int) -> str | None:  # noqa: A002
        rows = self.db.query("SELECT logo_file FROM channels WHERE id = ?", id)
        return rows[0].string("logo_file") if rows else None

    # MARK: Groups

    def groups(self) -> list[ChannelGroupInfo]:
        return [ChannelGroupInfo(id=row.int("id"), name=row.string("name"),  # type: ignore[arg-type]
                                 channelCount=row.int("n") or 0) for row in self.db.query("""
            SELECT g.id, g.name, COUNT(m.channel_id) AS n FROM channel_groups g
            LEFT JOIN channel_group_members m ON m.group_id = g.id GROUP BY g.id ORDER BY g.name COLLATE NOCASE
            """)]

    def create_group(self, name: str) -> ChannelGroupInfo:
        name = trim_whitespace(name)
        if name == "" or character_count(name) > 40:
            raise ChannelValidationError("A group needs a name of up to 40 characters.")

        def body() -> ChannelGroupInfo:
            existing = self.db.query("SELECT id, name FROM channel_groups WHERE name = ? COLLATE NOCASE", name)
            if existing:
                return ChannelGroupInfo(id=existing[0].int("id"), name=existing[0].string("name"),  # type: ignore[arg-type]
                                        channelCount=0)
            group_id = self.db.insert("INSERT INTO channel_groups (name) VALUES (?)", name)
            return ChannelGroupInfo(id=group_id, name=name, channelCount=0)

        return self.db.with_lock(body)

    # MARK: Renumbering

    def renumber_plan(self, group_id: int | None, start: int, step: int) -> list[RenumberChange]:
        """Numbers the group's channels (in their current order) from `start` in `step`s."""
        everything = self.summaries()
        targets = [c for c in everything if group_id is None or group_id in c.groupIDs]
        moving = {c.id for c in targets}
        staying: dict[int, str] = {}
        for channel in everything:
            if channel.id not in moving:
                staying.setdefault(channel.number, channel.name)
        changes = []
        for index, channel in enumerate(targets):
            to = start + index * step
            if to > self.max_number:
                conflict: str | None = "beyond 999"
            else:
                conflict = f"{to} {staying[to]}" if to in staying else None
            changes.append(RenumberChange(channelID=channel.id, name=channel.name, from_=channel.number, to=to,
                                          conflict=conflict))
        return changes

    def apply_renumber(self, changes: list[RenumberChange], now: str) -> None:
        # Move out of the way first so swaps don't trip the UNIQUE constraint.
        for change in changes:
            self.db.run("UPDATE channels SET number = ? WHERE id = ?", -change.channelID, change.channelID)
        for change in changes:
            self.db.run("UPDATE channels SET number = ?, updated_at = ? WHERE id = ?", change.to, now,
                        change.channelID)


def episode_code(season: int | None, episode: int | None) -> str:
    """`S1E2`-style code from the parts that are present (Swift's `compactMap ... joined()`)."""
    return (f"S{season}" if season is not None else "") + (f"E{episode}" if episode is not None else "")


def _copy_draft(draft: ChannelDraft) -> ChannelDraft:
    """Swift structs are values: validation works on a copy, programming included."""
    return copy.deepcopy(draft)


def _try_decode_rule(text: str | None) -> Any:
    """Swift `try? decoder.decode(SmartRule.self, from: Data(text.utf8))`."""
    if text is None:
        return None
    from primetime.rules.smart_rule import SmartRule
    try:
        return swiftjson.decode(SmartRule, swiftjson.loads(text.encode()))
    except DecodeError:
        return None


def _try_decode_rule_types(text: str | None) -> list[Any] | None:
    if text is None:
        return None
    from primetime.rules.smart_rule import RuleItemType
    try:
        return swiftjson.decode(list[RuleItemType], swiftjson.loads(text.encode()))
    except DecodeError:
        return None


def _retired_status(entry: ChannelEntry, db: Database) -> Any:
    """Swift `RetiredRules.status(of:db:)`, which is nil for every entry kind but rules and PrimeTime collections."""
    if entry.kind not in (EntryKind.rule, EntryKind.primeCollection):
        return None
    from primetime.rules.retired_rules import RetiredRules
    return RetiredRules.status(entry, db)

