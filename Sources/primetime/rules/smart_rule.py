"""Port of `Rules/SmartRule.swift`.

Smart Rules: conditions over the synced library, used by collections and channels.

Advanced Mode uses the expression syntax of the Jellyfin Auto Collections plugin
(https://github.com/KeksBombe/jellyfin-plugin-auto-collections, MIT License): AND, OR, NOT, parentheses and
KEYWORD "value", with comparisons inside the quotes (YEAR ">=1980"). PrimeTime adds its own keywords (SHOWNAME,
EPISODETITLE, SEASON, EPISODE, FOLDER, FAVORITE, LABEL), "=x" for exact text and "^x" for starts-with. Only the
syntax is borrowed; the parser and evaluator are PrimeTime's.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar

from primetime import swiftjson
from primetime.rules.swift_text import describe_double, int_from_double, swift_double, swift_round
from primetime.util import trim_whitespace

#: Swift `RetiredRules.keywords` and `RetiredRules.fieldKeys`, defined here so `RuleField.keywords` can leave them
#: out without importing `retired_rules` (which imports this module).
RETIRED_KEYWORDS: frozenset[str] = frozenset({"WATCHED", "UNWATCHED", "PLAYED", "UNPLAYED"})
RETIRED_FIELD_KEYS: frozenset[str] = frozenset({"watched"})


class Match(StrEnum):
    """Swift `SmartRule.Match`."""

    all = "all"
    any = "any"


@dataclass
class SmartRule:
    """A rule as the admin edits it: rows combined with Match all/any, or an Advanced Mode expression."""

    Match: ClassVar[type[Match]] = Match

    match: Match = Match.all
    rows: list[RuleRow] = field(default_factory=list)
    #: Advanced Mode text. When present it wins over the rows (which mirror it when it's flat).
    expr: str | None = None

    @classmethod
    def from_json(cls, value: Any) -> SmartRule:
        """Every key is optional; `null` is the default (Swift `decodeIfPresent`)."""
        container = _keyed(value)
        return cls(match=_if_present(container, "match", Match, Match.all),
                   rows=_if_present(container, "rows", list[RuleRow], None) or [],
                   expr=_if_present(container, "expr", str, None))

    @property
    def has_expression(self) -> bool:
        return bool(trim_whitespace(self.expr or ""))


def _keyed(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        if value is None:
            raise swiftjson.DecodeError.value_not_found()
        raise swiftjson.DecodeError.type_mismatch("Dictionary<String, Any>")
    return value


def _if_present(container: dict[str, Any], key: str, tp: Any, default: Any) -> Any:
    """Swift `decodeIfPresent(_:forKey:) ?? default`."""
    item = container.get(key)
    if item is None:
        return default
    try:
        return swiftjson.decode(tp, item)
    except swiftjson.DecodeError as error:
        error.path.insert(0, key)
        raise


@dataclass
class RuleRow:
    field: str
    op: str
    value: RuleValue


class RuleValue:
    """A condition's value: a list of names, a number, text or a yes/no (Swift enum `RuleValue`).

    Build one with `RuleValue.of_list`, `of_number`, `of_text` or `of_bool`; `case` is the Swift case name and
    `payload` its associated value."""

    __slots__ = ("case", "payload")

    def __init__(self, case: str, payload: Any):
        self.case = case
        self.payload = payload

    @classmethod
    def of_list(cls, values: list[str]) -> RuleValue:
        return cls("list", list(values))

    @classmethod
    def of_number(cls, number: float) -> RuleValue:
        return cls("number", float(number))

    @classmethod
    def of_text(cls, text: str) -> RuleValue:
        return cls("text", text)

    @classmethod
    def of_bool(cls, value: bool) -> RuleValue:
        return cls("bool", bool(value))

    @classmethod
    def from_json(cls, value: Any) -> RuleValue:
        """Tries `[String]`, then `Bool`, then `Double`, then `String`, like the Swift decoder."""
        if type(value) is list and all(type(item) is str for item in value):
            return cls.of_list(value)
        if value is True or value is False:
            return cls.of_bool(value)
        if type(value) is int or type(value) is float:
            return cls.of_number(float(value))
        if type(value) is str:
            return cls.of_text(value)
        if value is None:
            raise swiftjson.DecodeError.value_not_found()
        raise swiftjson.DecodeError.type_mismatch("String")

    def to_json(self) -> Any:
        return self.payload

    def __eq__(self, other: object) -> bool:
        return isinstance(other, RuleValue) and self.case == other.case and self.payload == other.payload

    def __hash__(self) -> int:
        return hash((self.case, tuple(self.payload) if self.case == "list" else self.payload))

    def __repr__(self) -> str:
        return f"RuleValue.{self.case}({self.payload!r})"

    @property
    def list(self) -> list[str]:  # noqa: A003 - Swift name
        if self.case == "list":
            return self.payload
        if self.case == "text":
            return [self.payload]
        return []

    @property
    def number(self) -> float | None:
        if self.case == "number":
            return self.payload
        if self.case == "text":
            return swift_double(self.payload)
        return None

    @property
    def text(self) -> str:
        if self.case == "text":
            return self.payload
        if self.case == "list":
            return ", ".join(self.payload)
        if self.case == "number":
            return RuleField.format(self.payload)
        return "yes" if self.payload else "no"


class RuleItemType(StrEnum):
    """The library item types a rule looks at. A matched show covers its episodes."""

    movie = "movie"
    show = "show"
    episode = "episode"
    video = "video"

    @property
    def item_kind(self) -> str:
        return "series" if self is RuleItemType.show else self.value


#: Swift `RuleItemType.channelDefault` and `RuleItemType.collectionDefault`.
RuleItemType.channelDefault = [RuleItemType.movie, RuleItemType.show, RuleItemType.episode, RuleItemType.video]  # type: ignore[attr-defined]
RuleItemType.collectionDefault = [RuleItemType.movie, RuleItemType.show]  # type: ignore[attr-defined]
RuleItemType.channel_default = RuleItemType.channelDefault  # type: ignore[attr-defined]
RuleItemType.collection_default = RuleItemType.collectionDefault  # type: ignore[attr-defined]
CHANNEL_DEFAULT_TYPES: list[RuleItemType] = RuleItemType.channelDefault  # type: ignore[attr-defined]
COLLECTION_DEFAULT_TYPES: list[RuleItemType] = RuleItemType.collectionDefault  # type: ignore[attr-defined]


class Kind(StrEnum):
    """Swift `RuleField.Kind`."""

    list = "list"
    number = "number"
    text = "text"
    bool = "bool"
    days = "days"


@dataclass(frozen=True)
class RuleField:
    Kind: ClassVar[type[Kind]] = Kind

    key: str
    label: str
    #: Singular, for summaries ("Genre is Comedy").
    one: str
    kind: Kind
    #: The keyword the expression form uses.
    keyword: str
    unit: str | None = None

    operators: ClassVar[dict[Kind, list[tuple[str, str]]]] = {
        Kind.list: [("any", "is any of"), ("all", "is all of"), ("not", "is none of")],
        Kind.number: [("=", "is"), ("!=", "is not"), (">=", "at least"), ("<=", "at most")],
        Kind.text: [("contains", "contains"), ("notContains", "does not contain"), ("is", "is"),
                    ("startsWith", "starts with")],
        Kind.bool: [("is", "is"), ("isNot", "is not")],
        Kind.days: [("withinDays", "in the last"), ("olderThanDays", "more than")],
    }

    # Filled in below: `all`, `retired`, `byKey`, `keywords`, `bareCategories`, `unsupported`.
    all: ClassVar[list[RuleField]]
    retired: ClassVar[list[RuleField]]
    byKey: ClassVar[dict[str, RuleField]]
    keywords: ClassVar[dict[str, str]]
    bareCategories: ClassVar[dict[str, str]]
    unsupported: ClassVar[list[str]]

    @staticmethod
    def format(number: float) -> str:
        """Whole numbers without a fraction, others to two places (Swift `RuleField.format`)."""
        if number == swift_round(number):
            return str(int_from_double(number))
        return describe_double(swift_round(number * 100) / 100)


#: In the order the visual editor lists them: the plan's fields first, then the extra Auto Collections ones.
RuleField.all = [
    RuleField("category", "Categories", "Category", Kind.list, "CATEGORY"),
    RuleField("genre", "Genres", "Genre", Kind.list, "GENRE"),
    RuleField("tag", "Tags", "Tag", Kind.list, "TAG"),
    RuleField("label", "Labels", "Label", Kind.list, "LABEL"),
    RuleField("score", "Quality Rating", "Quality rating", Kind.number, "SCORE"),
    RuleField("contentRating", "Content Rating", "Content rating", Kind.list, "RATING"),
    RuleField("duration", "Duration", "Duration", Kind.number, "RUNTIME", "min"),
    RuleField("showName", "Show Name", "Show name", Kind.text, "SHOWNAME"),
    RuleField("title", "Title", "Title", Kind.text, "TITLE"),
    RuleField("episodeTitle", "Episode Title", "Episode title", Kind.text, "EPISODETITLE"),
    RuleField("summary", "Summary", "Summary", Kind.text, "SUMMARY"),
    RuleField("season", "Season Number", "Season", Kind.number, "SEASON"),
    RuleField("episode", "Episode Number", "Episode", Kind.number, "EPISODE"),
    RuleField("year", "Year", "Year", Kind.number, "YEAR"),
    RuleField("cast", "Cast", "Cast", Kind.text, "ACTOR"),
    RuleField("director", "Directors", "Director", Kind.text, "DIRECTOR"),
    RuleField("folder", "Folder", "Folder", Kind.list, "FOLDER"),
    RuleField("favorite", "Favorited", "Favorited", Kind.bool, "FAVORITE"),
    RuleField("added", "Date Added", "Added", Kind.days, "ADDED", "days"),
    RuleField("released", "Date Released", "Released", Kind.days, "RELEASEDATE", "days"),
    RuleField("writer", "Writers", "Writer", Kind.text, "WRITER"),
    RuleField("producer", "Producers", "Producer", Kind.text, "PRODUCER"),
    RuleField("studio", "Studios", "Studio", Kind.list, "STUDIO"),
    RuleField("criticScore", "Critic Rating", "Critic rating", Kind.number, "CRITICSRATING"),
    RuleField("library", "Library", "Library", Kind.list, "LIBRARY"),
    RuleField("resolution", "Resolution", "Resolution", Kind.list, "RESOLUTION"),
    RuleField("audioChannels", "Audio Channels", "Audio channels", Kind.number, "CHANNELS"),
    RuleField("audioCodec", "Audio Codec", "Audio codec", Kind.text, "AUDIOCODEC"),
    RuleField("audioLanguage", "Audio Language", "Audio language", Kind.list, "LANG"),
    RuleField("subtitleLanguage", "Subtitle Language", "Subtitle language", Kind.list, "SUB"),
    RuleField("filename", "File Name", "File name", Kind.text, "FILENAME"),
]

#: Fields new rules can't use. Saved rules that use them keep their last resolved result (see RetiredRules).
RuleField.retired = [RuleField("watched", "Watched", "Watched", Kind.bool, "WATCHED")]

#: Every field, retired ones included, so saved rules still summarize and convert.
RuleField.byKey = {field.key: field for field in RuleField.all + RuleField.retired}


def _keywords() -> dict[str, str]:
    """Keywords and aliases (Auto Collections spellings included) to field keys."""
    keywords = {field.keyword: field.key for field in RuleField.all}
    aliases = {
        "GENRES": "genre", "TAGS": "tag", "LABELS": "label", "COMMUNITYRATING": "score", "USERRATING": "score",
        "PARENTALRATING": "contentRating", "PARENTAL": "contentRating", "CONTENTRATING": "contentRating",
        "DURATION": "duration", "LENGTH": "duration", "OVERVIEW": "summary", "DESCRIPTION": "summary", "PLOT": "summary",
        "CAST": "cast", "ADDEDDATE": "added", "RELEASE": "released", "CRITICS": "criticScore",
        "QUALITY": "resolution", "AUDIOCHANNELS": "audioChannels", "ACODEC": "audioCodec",
    }
    for keyword, key in aliases.items():
        keywords.setdefault(keyword, key)
    for keyword in RETIRED_KEYWORDS:
        keywords.pop(keyword, None)
    return keywords


RuleField.keywords = _keywords()

#: Bare words that mean a category.
RuleField.bareCategories = {"MOVIE": "Movie", "MOVIES": "Movie", "SHOW": "Show", "SHOWS": "Show",
                            "EPISODE": "Episode", "EPISODES": "Episode", "VIDEO": "Video", "VIDEOS": "Video"}

#: Auto Collections keywords PrimeTime's cache can't answer.
RuleField.unsupported = ["TAGLINE", "CUSTOMRATING", "CUSTOM", "PRODUCTIONLOCATION", "LOCATION", "COUNTRY", "HDR",
                         "VIDEORANGE", "DYNAMICRANGE", "EPISODEAIRDATE", "EPISODEAIR", "LASTAIR"]

# Snake-case aliases for the static members.
RuleField.by_key = RuleField.byKey  # type: ignore[attr-defined]
RuleField.bare_categories = RuleField.bareCategories  # type: ignore[attr-defined]

__all__ = ["CHANNEL_DEFAULT_TYPES", "COLLECTION_DEFAULT_TYPES", "Kind", "Match", "RETIRED_FIELD_KEYS",
           "RETIRED_KEYWORDS", "RuleField", "RuleItemType", "RuleRow", "RuleValue", "SmartRule"]
