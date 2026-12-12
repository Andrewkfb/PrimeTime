"""Port of `Rules/RuleEngine.swift`: `RuleItem`, the cached `RuleIndex` and rule evaluation.

Dates (`date_added`, `released`, `last_played`, `favorited_at`) are Unix times in seconds, like Swift `Date`'s
`timeIntervalSince1970`; `now` defaults to `time.time()`.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from primetime import swiftjson
from primetime.database.sqlite import Database, Row
from primetime.rules.language_names import LANGUAGE_NAMES
from primetime.rules.rule_expression import RuleNode
from primetime.rules.smart_rule import Kind, RuleField, RuleItemType, RuleRow
from primetime.rules.swift_text import (
    character_count,
    contains,
    has_prefix,
    last_path_component,
    localized_case_insensitive_contains,
    localized_compare_key,
    prefix,
    string_key,
    swift_lower,
    swift_round,
    trim_whitespaces,
)
from primetime.util import swift_int, trim_whitespace

_INT_MAX = 2**63 - 1


@dataclass(slots=True)
class RuleItem:
    """One library item with everything a rule can ask about, episodes filled in from their series."""

    id: int
    #: movie, series, episode or video
    kind: str
    title: str
    sort_title: str
    series_id: int | None
    series_title: str | None
    series_sort_title: str | None
    video_group_id: int | None
    group_order: int | None
    season: int | None
    episode: int | None
    year: int | None
    runtime_minutes: float | None
    genres: list[str]
    labels: list[str]
    tech_tags: list[str]
    studios: list[str]
    content_rating: str | None
    score: float | None
    critic_score: float | None
    #: The summary. PERFORMANCE: the index stores a non-ASCII summary as UTF-8 bytes (`summary_text` reads it back):
    #: Python keeps text with a character past U+00FF, such as a curly quote, at 2 or 4 bytes per character, which
    #: doubled the index's largest field.
    overview: str | bytes
    cast: list[str]
    directors: list[str]
    writers: list[str]
    producers: list[str]
    folders: list[str]
    library: str | None
    resolution: str | None
    audio_channels: float | None
    audio_codec: str | None
    audio_languages: list[str]
    subtitle_languages: list[str]
    filename: str | None
    favorite: bool
    played: bool
    date_added: float | None
    released: float | None
    last_played: float | None
    favorited_at: float | None
    #: Can go on a channel (present, direct-playable, has a runtime).
    playable: bool

    @property
    def summary_text(self) -> str:
        """`overview` as text."""
        overview = self.overview
        if type(overview) is bytes:
            return overview.decode("utf-8", "surrogatepass")
        return overview  # type: ignore[return-value]

    @property
    def category(self) -> str:
        return {"movie": "Movie", "series": "Show", "episode": "Episode"}.get(self.kind, "Video")


# MARK: Dates

_ISO = re.compile(r"\s*([0-9]{1,4})-([0-9]{1,2})-([0-9]{1,2})[T]([0-9]{1,2}):([0-9]{1,2}):([0-9]{1,2})"
                  r"(?:[Zz]|GMT|UTC|([+-])([0-9]{2})(?::?([0-9]{1,2}))?)\s*\Z", re.ASCII)
_UNIX_JULIAN_DAY = 2440588
_GREGORIAN_START = (1582, 10, 15)


def _julian_day(year: int, month: int, day: int) -> int:
    """The Julian day number of a date, Julian calendar before 15 October 1582 as ICU's calendar has it. Days past
    the end of the month roll over, as `ISO8601DateFormatter` allows."""
    if (year, month, day) >= _GREGORIAN_START:
        return date(year, month, 1).toordinal() + day - 1 + 1721425
    a = (14 - month) // 12
    y = year + 4800 - a
    m = month + 12 * a - 3
    return day + (153 * m + 2) // 5 + 365 * y + y // 4 - 32083


def parse_iso8601(text: str) -> float | None:
    """`ISO8601DateFormatter` with `.withInternetDateTime` for the forms the library cache holds: a date and time
    with `Z` or a numeric offset. Fractional seconds are not accepted (callers cut them off first)."""
    match = _ISO.match(text)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(match.group(index)) for index in range(1, 7))
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour <= 24 and minute <= 59 and second <= 59 and year >= 1):
        return None
    days = _julian_day(year, month, day) - _UNIX_JULIAN_DAY
    seconds = days * 86_400 + hour * 3600 + minute * 60 + second
    if match.group(7):
        offset = int(match.group(8)) * 3600 + int(match.group(9) or 0) * 60
        seconds -= offset if match.group(7) == "+" else -offset
    return float(seconds)


def _parse_date(text: str) -> float | None:
    count = len(text) if text.isascii() else character_count(text)
    trimmed = prefix(text, 19) + "Z" if count > 19 else text
    value = parse_iso8601(trimmed)
    return value if value is not None else parse_iso8601(text)


def localized_language_name(code: str) -> str | None:
    """`Locale(identifier: "en").localizedString(forLanguageCode:)`: the language subtag (up to `-`, `_`, `.` or `@`),
    any case."""
    language = re.split(r"[-_.@]", code, maxsplit=1)[0].lower()
    return LANGUAGE_NAMES.get(language)


def _strings(text: str | None) -> list[str]:
    if text is None:
        return []
    try:
        return swiftjson.decode(list[str], swiftjson.loads(text))
    except swiftjson.DecodeError:
        return []


def _decoded_list(text: str | None, cls: Any) -> list[Any]:
    if text is None:
        return []
    try:
        return swiftjson.decode(list[cls], swiftjson.loads(text))
    except swiftjson.DecodeError:
        return []


@dataclass
class RuleIndex:
    """A shared immutable snapshot, invalidated by database writes; evaluating is in memory."""

    items: list[RuleItem]
    by_id: dict[int, int]
    personal_data_available: bool = True
    #: Playable episodes of each series in season/episode order.
    episodes_by_series: dict[int, list[int]] = field(default_factory=dict)
    #: Playable videos of each group in filename order.
    videos_by_group: dict[int, list[int]] = field(default_factory=dict)
    #: Every present episode and video, playable or not (for counting skipped files).
    all_episodes_by_series: dict[int, list[int]] = field(default_factory=dict)
    all_videos_by_group: dict[int, list[int]] = field(default_factory=dict)

    def item(self, id: int) -> RuleItem | None:  # noqa: A002 - Swift label
        offset = self.by_id.get(id)
        return self.items[offset] if offset is not None else None

    @staticmethod
    def load(db: Database) -> RuleIndex:
        """The shared index, built on first use after any database write (`db.cached_rule_index`)."""
        def body() -> RuleIndex:
            cached = db.cached_rule_index
            if cached is not None:
                return cached
            index = RuleIndex._load_uncached(db)
            db.cached_rule_index = index
            return index
        return db.with_lock(body)

    @staticmethod
    def load_fresh(db: Database) -> RuleIndex:
        """A fresh index that bypasses and leaves alone the shared cache (the upgrade capture reads mid-migration)."""
        return RuleIndex._load_uncached(db)

    @staticmethod
    def _load_uncached(db: Database) -> RuleIndex:
        from primetime.library.library_sql import LibrarySQL
        from primetime.providers.library_provider import ProviderPerson, ProviderStream
        from primetime.sync.personal_data_cache import PersonalDataCache

        sql = f"""\
SELECT i.*, s.title AS s_title, s.sort_title AS s_sort, s.genres AS s_genres, s.tags AS s_tags, s.studios AS s_studios,
  s.official_rating AS s_rating, s.community_rating AS s_score, s.critic_rating AS s_critic, s.people AS s_people,
  s.overview AS s_overview, g.name AS group_name, l.name AS library_name,
  ({LibrarySQL.schedulable("i")}) AS is_playable
FROM items i LEFT JOIN items s ON s.id = i.series_id LEFT JOIN video_groups g ON g.id = i.video_group_id
LEFT JOIN libraries l ON l.id = i.library_id
WHERE i.missing = 0 AND i.kind IN ('movie', 'series', 'episode', 'video')"""
        items: list[RuleItem] = []
        # PERFORMANCE: every row and JSON value read here is a new object, so the index held one copy of "Drama", a
        # series' title, a library's name or a ["HD", "Stereo"] list per item. `one` keeps the first equal string and
        # `same` the first equal list (the values are unchanged; the index is a read-only snapshot, so its lists are
        # never mutated), and a series' JSON is decoded once instead of once per episode.
        shared: dict[Any, Any] = {}
        one = shared.setdefault
        lists: dict[tuple[str, ...], list[str]] = {}
        series_json: dict[tuple[str, str], list[Any]] = {}

        def same(values: list[str]) -> list[str]:
            return lists.setdefault(tuple(values), values)

        def strings(text: str | None) -> list[str]:
            return [one(value, value) for value in _strings(text)]

        def series_value(column: str, text: str | None, decode: Callable[[str | None], list[Any]]) -> list[Any]:
            """A series' decoded JSON column, shared by its episodes (callers copy or only read it)."""
            if text is None:
                return decode(text)
            key = (column, text)
            cached = series_json.get(key)
            if cached is None:
                cached = series_json[key] = decode(text)
            return cached

        def people(text: str | None) -> list[Any]:
            return _decoded_list(text, ProviderPerson)

        # Rows are read one at a time: holding every row (people and streams JSON included) at once tripled the
        # memory this load needs on a large library.
        def add(row: Row) -> None:
            kind = row.string("kind") or "movie"
            kind = one(kind, kind)
            is_episode = kind == "episode"
            all_people = _decoded_list(row.string("people"), ProviderPerson) \
                + (series_value("people", row.string("s_people"), people) if is_episode else [])

            def named(types: set[str], people: list[Any] = all_people) -> list[str]:
                seen: set[str] = set()
                names: list[str] = []
                for person in people:
                    if person.type in types:
                        key = string_key(person.name)
                        if key not in seen:
                            seen.add(key)
                            names.append(one(person.name, person.name))
                return names

            stream_list = _decoded_list(row.string("streams"), ProviderStream)
            height = row.int("height")
            resolution: str | None = None
            tech: list[str] = []
            if height is not None:
                resolution = ("4K" if height >= 2000 else "1440p" if height >= 1300 else "1080p" if height >= 1000
                              else "720p" if height >= 700 else "SD")
                tech.append("4K" if height >= 2000 else "HD" if height >= 700 else "SD")
            codec = row.string("video_codec")
            if codec is not None and swift_lower(codec) in ("hevc", "h265"):
                tech.append("HEVC")
            channels = row.int("audio_channels")
            if channels is not None:
                tech.append("7.1" if channels >= 8 else "5.1" if channels >= 6 else "Stereo")
            own_genres, own_tags, own_studios = (strings(row.string("genres")), strings(row.string("tags")),
                                                 strings(row.string("studios")))
            folders: list[str] = []
            group = row.string("group_name")
            if group is not None:
                group = one(group, group)
                folders.append(group)
                relative = row.string("relative_path")
                if relative is not None:
                    directories = [part for part in relative.split("/") if part][:-1]
                    if directories:
                        sub = "/".join(directories)
                        nested = group + "/" + sub
                        folders += [one(nested, nested), one(sub, sub)]

            def languages(stream_type: str, streams: list[Any] = stream_list) -> list[str]:
                out: list[str] = []
                for stream in streams:
                    if stream.type != stream_type:
                        continue
                    code = stream.language
                    if code is None or code == "und":
                        continue
                    out.append(one(code, code))
                    name = localized_language_name(code)
                    if name is not None:
                        out.append(name)
                return out

            ticks = row.int64("runtime_ticks")
            runtime = ticks / 600_000_000 if ticks is not None else None
            year = row.int("year")
            if year is None:
                premiere = row.string("premiere_date")
                year = swift_int(prefix(premiere, 4)) if premiere is not None else None
            path = row.string("path")
            series_title = row.string("title") if kind == "series" else row.string("s_title")
            series_sort_title = row.string("sort_title") if kind == "series" else row.string("s_sort")
            content_rating = _first(row.string("official_rating"), row.string("s_rating") if is_episode else None)
            overview: str | bytes | None = row.string("overview")
            if overview is None:
                overview = (row.string("s_overview") or "") if is_episode else ""
                overview = one(overview, overview)
            elif not overview.isascii():  # type: ignore[union-attr]
                overview = overview.encode("utf-8", "surrogatepass")  # type: ignore[union-attr]
            library = row.string("library_name")
            audio_codec = row.string("audio_codec")
            items.append(RuleItem(
                id=row.int("id"), kind=kind, title=row.string("title") or "", sort_title=row.string("sort_title") or "",
                series_id=row.int("series_id"),
                series_title=one(series_title, series_title),
                series_sort_title=one(series_sort_title, series_sort_title),
                video_group_id=row.int("video_group_id"), group_order=row.int("group_order"),
                season=row.int("season_number") if is_episode else None,
                episode=row.int("episode_number") if is_episode else None,
                year=year, runtime_minutes=None if kind == "series" else runtime,
                genres=same(series_value("genres", row.string("s_genres"), strings)
                            if not own_genres and is_episode else own_genres),
                labels=same(own_tags + (series_value("tags", row.string("s_tags"), strings) if is_episode else [])),
                tech_tags=same(tech),
                studios=same(series_value("studios", row.string("s_studios"), strings)
                             if not own_studios and is_episode else own_studios),
                content_rating=one(content_rating, content_rating),
                score=_first(row.double("community_rating"), row.double("s_score") if is_episode else None),
                critic_score=_first(row.double("critic_rating"), row.double("s_critic") if is_episode else None),
                overview=overview,
                cast=same(named({"Actor", "GuestStar"})), directors=same(named({"Director"})),
                writers=same(named({"Writer"})), producers=same(named({"Producer"})), folders=same(folders),
                library=one(library, library),
                resolution=resolution, audio_channels=float(channels) if channels is not None else None,
                audio_codec=one(audio_codec, audio_codec), audio_languages=same(languages("Audio")),
                subtitle_languages=same(languages("Subtitle")),
                filename=last_path_component(path) if path is not None else None,
                favorite=row.bool("favorite") or False, played=row.bool("played") or False,
                date_added=_optional_date(row.string("date_added")), released=_optional_date(row.string("premiere_date")),
                last_played=_optional_date(row.string("last_played")),
                favorited_at=_optional_date(row.string("favorited_at")),
                playable=row.bool("is_playable") or False))

        db.for_each_row(add, sql)
        by_id = {item.id: offset for offset, item in enumerate(items)}
        episodes: dict[int, list[RuleItem]] = {}
        videos: dict[int, list[RuleItem]] = {}
        for item in items:
            if item.kind == "episode" and item.series_id is not None:
                episodes.setdefault(item.series_id, []).append(item)
            if item.kind == "video" and item.video_group_id is not None:
                videos.setdefault(item.video_group_id, []).append(item)
        for member in db.query("SELECT group_id, item_id FROM video_group_members"):
            item_id, group_id = member.int("item_id"), member.int("group_id")
            offset = by_id.get(item_id) if item_id is not None else None
            if offset is not None and group_id is not None \
                    and not any(video.id == item_id for video in videos.get(group_id, [])):
                videos.setdefault(group_id, []).append(items[offset])
        all_episodes = {
            series: sorted(episode_list, key=lambda e: (e.season if e.season is not None else 9999,
                                                        e.episode if e.episode is not None else 9999,
                                                        string_key(e.sort_title)))
            for series, episode_list in episodes.items()}
        all_videos = {
            group_id: sorted(video_list, key=lambda v: (v.group_order if v.group_order is not None else _INT_MAX, v.id))
            for group_id, video_list in videos.items()}
        state = PersonalDataCache(db).state()
        return RuleIndex(
            items=items, by_id=by_id, personal_data_available=getattr(state, "value", state) == "ready",
            episodes_by_series={key: [e.id for e in value if e.playable] for key, value in all_episodes.items()},
            videos_by_group={key: [v.id for v in value if v.playable] for key, value in all_videos.items()},
            all_episodes_by_series={key: [e.id for e in value] for key, value in all_episodes.items()},
            all_videos_by_group={key: [v.id for v in value] for key, value in all_videos.items()})

    # MARK: Evaluating

    kind_order = {"movie": 0, "series": 1, "episode": 2, "video": 3}

    def evaluate(self, node: RuleNode | None, types: list[RuleItemType] | list[str],
                 now: float | None = None) -> list[RuleItem]:
        """Items matching the rule among the given types, in display order. A matched show covers its episodes."""
        if node is None or not types:
            return []
        current = time.time() if now is None else now
        kinds = {RuleItemType(item_type).item_kind for item_type in types}
        matches = [item for item in self.items if item.kind in kinds and self.test(item, node, current)]
        shows = {item.id for item in matches if item.kind == "series"}
        if shows:
            matches = [item for item in matches if not (item.kind == "episode" and item.series_id in shows)]
        return sorted(matches, key=RuleIndex.display_key)

    @staticmethod
    def display_key(item: RuleItem) -> tuple[Any, ...]:
        """A sort key equivalent to Swift `displayOrder(_:_:)`."""
        rank = RuleIndex.kind_order.get(item.kind, 9)
        if item.kind == "episode":
            return (rank, string_key(item.series_sort_title or ""), item.series_id or 0,
                    item.season if item.season is not None else 9999,
                    item.episode if item.episode is not None else 9999)
        if item.kind == "video":
            return (rank, string_key(item.folders[0] if item.folders else ""), item.video_group_id or 0,
                    item.group_order if item.group_order is not None else _INT_MAX)
        return (rank, string_key(item.sort_title), item.id)

    @staticmethod
    def display_order(a: RuleItem, b: RuleItem) -> bool:
        """Swift `displayOrder(_:_:)`: whether `a` sorts before `b`."""
        return RuleIndex.display_key(a) < RuleIndex.display_key(b)

    def leaves(self, item: RuleItem) -> list[int]:
        """Swift `leaves(of:)`: playable items an item stands for: a show's episodes, or the item itself."""
        if item.kind == "series":
            return self.episodes_by_series.get(item.id, [])
        return [item.id] if item.playable else []

    def test(self, item: RuleItem, node: RuleNode, now: float) -> bool:
        return self._match(item, node, now) is True

    def _match(self, item: RuleItem, node: RuleNode, now: float) -> bool | None:
        """Unknown personal data stays unknown through NOT. An independent true OR or false AND term can still
        determine the result."""
        if node.kind == "and":
            return self._combine(item, node.nodes, False, now)
        if node.kind == "or":
            return self._combine(item, node.nodes, True, now)
        if node.kind == "not":
            result = self._match(item, node.inner, now)
            return None if result is None else not result
        row = node.row
        assert row is not None
        if not self.personal_data_available and row.field in ("favorite", "watched"):
            return None
        return self._test_row(item, row, now)

    def _combine(self, item: RuleItem, nodes: list[RuleNode], decisive: bool, now: float) -> bool | None:
        complete = True
        for node in nodes:
            result = self._match(item, node, now)
            if result is decisive:
                return decisive
            if result is None:
                complete = False
        return (not decisive) if complete else None

    def _test_row(self, item: RuleItem, row: RuleRow, now: float) -> bool:
        rule_field = RuleField.byKey.get(row.field)
        if rule_field is None:
            return False
        kind = rule_field.kind
        if kind == Kind.list:
            have = {string_key(swift_lower(value)) for value in self._list_value(item, row.field)}
            want = [string_key(swift_lower(value)) for value in row.value.list]
            if row.op == "all":
                return all(value in have for value in want)
            if row.op == "not":
                return not any(value in have for value in want)
            return any(value in have for value in want)
        if kind == Kind.number:
            target = row.value.number
            if target is None:
                return False
            value = self._number_value(item, row.field)
            if value is None:
                return row.op == "!="
            if row.op == "!=":
                return swift_round(value * 100) != swift_round(target * 100)
            if row.op == ">=":
                return value >= target
            if row.op == "<=":
                return value <= target
            if row.op == ">":
                return value > target
            if row.op == "<":
                return value < target
            return swift_round(value * 100) == swift_round(target * 100)
        if kind == Kind.text:
            values = [swift_lower(value) for value in self._text_values(item, row.field)]
            target = swift_lower(row.value.text)
            joined = ", ".join(values)
            if row.op == "notContains":
                return not contains(joined, target)
            if row.op == "is":
                key = string_key(target)
                return any(string_key(value) == key for value in values)
            if row.op == "startsWith":
                return any(has_prefix(value, target) for value in values)
            return bool(joined) and contains(joined, target)
        if kind == Kind.bool:
            value = item.played if row.field == "watched" else item.favorite
            return not value if row.op == "isNot" else value
        moment = item.date_added if row.field == "added" else item.released
        days = row.value.number
        if moment is None or days is None:
            return False
        cutoff = now + (-days * 86_400)
        return moment < cutoff if row.op == "olderThanDays" else moment >= cutoff

    @staticmethod
    def _list_value(item: RuleItem, key: str) -> list[str]:
        if key == "category":
            return [item.category]
        if key == "genre":
            return item.genres
        if key == "tag":
            return item.tech_tags + item.labels
        if key == "label":
            return item.labels
        if key == "contentRating":
            return [item.content_rating] if item.content_rating is not None else []
        if key == "folder":
            return item.folders
        if key == "studio":
            return item.studios
        if key == "library":
            return [item.library] if item.library is not None else []
        if key == "resolution":
            return [item.resolution] if item.resolution is not None else []
        if key == "audioLanguage":
            return item.audio_languages
        if key == "subtitleLanguage":
            return item.subtitle_languages
        return []

    @staticmethod
    def _number_value(item: RuleItem, key: str) -> float | None:
        if key == "score":
            return item.score
        if key == "criticScore":
            return item.critic_score
        if key == "duration":
            return item.runtime_minutes
        if key == "season":
            return float(item.season) if item.season is not None else None
        if key == "episode":
            return float(item.episode) if item.episode is not None else None
        if key == "year":
            return float(item.year) if item.year is not None else None
        if key == "audioChannels":
            return item.audio_channels
        return None

    @staticmethod
    def _text_values(item: RuleItem, key: str) -> list[str]:
        if key == "showName":
            return [item.series_title] if item.series_title is not None else []
        if key == "title":
            return [item.title]
        if key == "episodeTitle":
            return [item.title] if item.kind == "episode" else []
        if key == "summary":
            return [item.summary_text] if item.overview else []
        if key == "cast":
            return item.cast
        if key == "director":
            return item.directors
        if key == "writer":
            return item.writers
        if key == "producer":
            return item.producers
        if key == "audioCodec":
            return [item.audio_codec] if item.audio_codec is not None else []
        if key == "filename":
            return [item.filename] if item.filename is not None else []
        return []

    # MARK: Suggestions

    def suggestions(self, key: str, limit: int = 400, query: str = "") -> list[str]:
        """Swift `suggestions(for:limit:query:)`: values from the library for a field's chips and autocomplete."""
        search = trim_whitespace(query)
        seen: set[str] = set()
        out: list[str] = []

        def matches(value: str) -> bool:
            return not search or localized_case_insensitive_contains(value, search)

        def add(values: list[str]) -> None:
            for value in values:
                trimmed = trim_whitespaces(value)
                if trimmed and matches(trimmed):
                    lowered = string_key(swift_lower(trimmed))
                    if lowered not in seen:
                        seen.add(lowered)
                        out.append(trimmed)

        if key == "category":
            return [value for value in ("Movie", "Show", "Episode", "Video") if matches(value)]
        if key == "tag":
            add(["HD", "4K", "SD", "HEVC", "5.1", "7.1", "Stereo"])
            for item in self.items:
                add(item.labels)
        elif key == "resolution":
            return [value for value in ("4K", "1440p", "1080p", "720p", "SD") if matches(value)]
        elif key == "showName":
            for item in self.items:
                if item.kind == "series":
                    add([item.title])
        elif key == "title":
            for item in self.items:
                if item.kind in ("movie", "series"):
                    add([item.title])
        else:
            values = {
                "genre": lambda item: item.genres,
                "label": lambda item: item.labels,
                "contentRating": lambda item: [item.content_rating] if item.content_rating is not None else [],
                "folder": lambda item: item.folders,
                "studio": lambda item: item.studios,
                "library": lambda item: [item.library] if item.library is not None else [],
                "cast": lambda item: item.cast,
                "director": lambda item: item.directors,
                "writer": lambda item: item.writers,
                "producer": lambda item: item.producers,
                "audioLanguage": lambda item: item.audio_languages,
                "subtitleLanguage": lambda item: item.subtitle_languages,
                "audioCodec": lambda item: [item.audio_codec] if item.audio_codec is not None else [],
            }.get(key)
            if values is not None:
                for item in self.items:
                    add(values(item))
        # SWIFT-PARITY: Swift sorts with `localizedCaseInsensitiveCompare` (ICU collation); `localized_compare_key`
        # approximates it. The order only affects the editor's suggestion list.
        ordered = out if key == "folder" else sorted(out, key=localized_compare_key)
        return ordered[:limit]


def _first(value: Any, fallback: Any) -> Any:
    """Swift `value ?? fallback`."""
    return value if value is not None else fallback


def _optional_date(text: str | None) -> float | None:
    return _parse_date(text) if text is not None else None
