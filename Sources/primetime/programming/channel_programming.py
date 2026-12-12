"""Port of `Programming/ChannelProgramming.swift`: a channel's programmed day templates, slots and filler settings.

Synthesized Swift `Decodable` requires every non-optional key even when the property has a default value, so those
fields use `json_field(required=True, ...)`. Only `ChannelProgramming` itself decodes missing keys as defaults.
"""
from __future__ import annotations

import unicodedata
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from primetime import swiftjson
from primetime.core.channels import OrderMode
from primetime.core.logos import character_count
from primetime.programming.program_list import ChannelEntry, EntryKind
from primetime.programming.schedule_day import Calendar
from primetime.swiftjson import DecodeError, json_field
from primetime.util import swift_int

#: Swift `CharacterSet.whitespaces`: tab and the Zs space separators.
WHITESPACES = "\t                　"


def trim_whitespaces(value: str) -> str:
    """Swift `trimmingCharacters(in: .whitespaces)`."""
    return value.strip(WHITESPACES)


def _uuid_string() -> str:
    """Swift `UUID().uuidString` (uppercase)."""
    return str(uuid.uuid4()).upper()


def _swift_set_count(values: list[str]) -> int:
    """`Set(values).count`: Swift strings are equal when canonically equivalent."""
    return len({unicodedata.normalize("NFC", value) for value in values})


@dataclass
class ProgramSlot:
    class Order(StrEnum):
        inOrder = "inOrder"
        seasonEpisode = "seasonEpisode"
        shuffle = "shuffle"
        random = "random"
        shuffleShows = "shuffleShows"
        custom = "custom"
        show = "show"
        season = "season"
        miniMarathon = "miniMarathon"

    class Amount(StrEnum):
        one = "one"
        episodeParts = "episodeParts"
        count = "count"
        all = "all"
        duration = "duration"
        untilNext = "untilNext"

    class Tail(StrEnum):
        next = "next"
        filler = "filler"
        offAir = "offAir"

    class Rotation(StrEnum):
        mix = "mix"
        ordered = "ordered"
        shuffled = "shuffled"

    class Guide(StrEnum):
        each = "each"
        block = "block"
        hidden = "hidden"

    class Filler(StrEnum):
        channel = "channel"
        folder = "folder"
        none = "none"

    id: str = json_field(required=True, default_factory=_uuid_string)
    #: None means all channel content. A copied entry is stable when the content list is reordered.
    entry: ChannelEntry | None = None
    season: int | None = None
    order: Order = json_field(required=True, default=Order.custom)
    #: None means right after the previous slot; otherwise local minutes since midnight.
    startMinute: int | None = None
    skipIfLate: bool = json_field(required=True, default=False)
    amount: Amount = json_field(required=True, default=Amount.untilNext)
    count: int = json_field(required=True, default=1)
    minutes: int = json_field(required=True, default=60)
    tail: Tail = json_field(required=True, default=Tail.next)
    trim: bool = json_field(required=True, default=False)
    discardAttempts: int = json_field(required=True, default=0)
    rotation: Rotation = json_field(required=True, default=Rotation.mix)
    guide: Guide = json_field(required=True, default=Guide.each)
    title: str = json_field(required=True, default="")
    filler: Filler = json_field(required=True, default=Filler.channel)
    fillerFolder: str | None = None


@dataclass
class DayTemplate:
    class Match(StrEnum):
        everyDay = "everyDay"
        weekdays = "weekdays"
        weekends = "weekends"
        chosen = "chosen"
        yearly = "yearly"

    id: str = json_field(required=True, default_factory=_uuid_string)
    name: str = json_field(required=True, default="Every day")
    match: Match = json_field(required=True, default=Match.everyDay)
    #: Calendar weekday: Sunday = 1.
    days: list[int] = json_field(required=True, default_factory=list)
    dateStart: str = json_field(required=True, default="12-01")
    dateEnd: str = json_field(required=True, default="12-24")
    slots: list[ProgramSlot] = json_field(required=True, default_factory=list)

    def matches(self, date: float, calendar: Calendar) -> bool:
        weekday = calendar.weekday(date)
        match self.match:
            case DayTemplate.Match.everyDay:
                return True
            case DayTemplate.Match.weekdays:
                return 2 <= weekday <= 6
            case DayTemplate.Match.weekends:
                return weekday == 1 or weekday == 7
            case DayTemplate.Match.chosen:
                return weekday in self.days
            case _:
                month, day = calendar.month_day(date)
                key = f"{month:02d}-{day:02d}"
                if self.dateStart <= self.dateEnd:
                    return self.dateStart <= key <= self.dateEnd
                return key >= self.dateStart or key <= self.dateEnd


@dataclass
class DatedOverride:
    date: str
    template: DayTemplate

    @property
    def day_template(self) -> DayTemplate:
        """Swift `dayTemplate`. Override keys isolate sequence/rotation cursors from recurring templates."""
        result = DayTemplate(id="@date/" + self.date, name=self.template.name, match=DayTemplate.Match.everyDay,
                             days=[], dateStart=self.template.dateStart, dateEnd=self.template.dateEnd,
                             slots=self.template.slots)
        # Recurrence conditions on the copied template have no meaning for a dated override.
        return result


@dataclass
class FillerSettings:
    class Amount(StrEnum):
        clips = "clips"
        minutes = "minutes"

    class Placement(StrEnum):
        before = "before"
        after = "after"
        both = "both"

    class Order(StrEnum):
        ordered = "ordered"
        shuffle = "shuffle"

    class Padding(StrEnum):
        off = "off"
        halfHour = "halfHour"
        hour = "hour"
        quarterHour = "quarterHour"

    folder: str | None = None
    amount: Amount = json_field(required=True, default=Amount.clips)
    clips: int = json_field(required=True, default=1)
    minutes: int = json_field(required=True, default=2)
    placement: Placement = json_field(required=True, default=Placement.after)
    order: Order = json_field(required=True, default=Order.shuffle)
    padding: Padding = json_field(required=True, default=Padding.off)
    trim: bool = json_field(required=True, default=True)
    #: None means the off-air slate. Otherwise this one video repeats to fill the gap.
    fallbackItemID: int | None = None


def _if_present(value: dict[str, Any], key: str, cls: Any, default: Any) -> Any:
    """Swift `decodeIfPresent(...) ?? default`: a missing key or null gives the default."""
    item = value.get(key)
    if item is None:
        return default
    try:
        return swiftjson.decode(cls, item)
    except DecodeError as error:
        error.path.insert(0, key)
        raise


@dataclass
class ChannelProgramming:
    class Mode(StrEnum):
        simple = "simple"
        programmed = "programmed"

    mode: Mode = Mode.simple
    randomStart: bool = False
    keepPartsTogether: bool = True
    shuffleSlots: bool = False
    templates: list[DayTemplate] = field(default_factory=list)
    overrides: list[DatedOverride] = field(default_factory=list)
    filler: FillerSettings = field(default_factory=FillerSettings)

    @classmethod
    def from_json(cls, value: Any) -> ChannelProgramming:
        """Swift's custom `init(from:)`: every key is optional."""
        if type(value) is not dict:
            if value is None:
                raise DecodeError.value_not_found()
            raise DecodeError.type_mismatch("Dictionary<String, Any>")
        return cls(mode=_if_present(value, "mode", ChannelProgramming.Mode, ChannelProgramming.Mode.simple),
                   randomStart=_if_present(value, "randomStart", bool, False),
                   keepPartsTogether=_if_present(value, "keepPartsTogether", bool, True),
                   shuffleSlots=_if_present(value, "shuffleSlots", bool, False),
                   templates=_if_present(value, "templates", list[DayTemplate], []),
                   overrides=_if_present(value, "overrides", list[DatedOverride], []),
                   filler=_if_present(value, "filler", FillerSettings, FillerSettings()))

    def validate(self, entries: list[ChannelEntry], simple_order: OrderMode) -> None:
        """Swift `validate(entries:simpleOrder:)` (mutating): seeds a default template, then checks every limit.
        Raises `ChannelValidationError`."""
        from primetime.channels.channel_store import ChannelValidationError

        if self.mode == ChannelProgramming.Mode.programmed and not self.templates:
            slot = ProgramSlot()
            slot.id = "default"
            slot.startMinute = 0
            order = ProgramSlot.Order
            slot.order = (order.shuffle if simple_order == OrderMode.random
                          else order.inOrder if simple_order == OrderMode.releaseDate
                          else order.custom if simple_order == OrderMode.custom
                          else order.show if simple_order == OrderMode.show
                          else order.season if simple_order == OrderMode.season
                          else order.miniMarathon if simple_order == OrderMode.miniMarathon
                          else order.seasonEpisode)
            self.templates = [DayTemplate(id="default", slots=[slot])]

        def check(condition: bool, message: str) -> None:
            if not condition:
                raise ChannelValidationError(message)

        check(len(self.templates) <= 8, "A channel can have up to 8 day templates.")
        check(_swift_set_count([t.id for t in self.templates]) == len(self.templates), "Day templates need unique IDs.")
        check(not any(t.id.startswith("@date/") for t in self.templates), "Day template IDs cannot start with @date/.")
        check(len(self.overrides) <= 366,
              "A channel can keep up to 366 dated overrides. Remove expired dates to add more.")
        check(all(ChannelProgramming.valid_date(o.date) for o in self.overrides),
              "Override dates use a valid YYYY-MM-DD date.")
        check(_swift_set_count([o.date for o in self.overrides]) == len(self.overrides),
              "A channel can have only one override per date.")
        for template in self.all_templates:
            check(template.id != "" and character_count(template.id) <= 80
                  and trim_whitespaces(template.name) != "" and character_count(template.name) <= 80,
                  "Give each day template a name of up to 80 characters.")
            check(all(1 <= day <= 7 for day in template.days)
                  and (template.match != DayTemplate.Match.chosen or len(template.days) > 0),
                  "Choose at least one valid day.")
            check(ChannelProgramming.valid_month_day(template.dateStart)
                  and ChannelProgramming.valid_month_day(template.dateEnd),
                  "Yearly dates use MM-DD, such as 12-01.")
            check(1 <= len(template.slots) <= 100, "Each day template needs 1–100 slots.")
            check(_swift_set_count([s.id for s in template.slots]) == len(template.slots),
                  "Slots need unique IDs within their template.")
            for slot in template.slots:
                check(slot.id != "" and character_count(slot.id) <= 80, "Each slot needs an ID.")
                check(slot.startMinute is None or 0 <= slot.startMinute <= 1439,
                      "Set a slot time between midnight and 11:59 PM.")
                check(1 <= slot.count <= 50 and 15 <= slot.minutes <= 720 and 0 <= slot.discardAttempts <= 10,
                      "Slot counts are 1–50, durations 15–720 minutes, and fit attempts 0–10.")
                check(character_count(slot.title) <= 120
                      and (slot.guide != ProgramSlot.Guide.block or trim_whitespaces(slot.title) != ""),
                      "A guide block needs a title of up to 120 characters.")
                if slot.entry is not None:
                    check(slot.entry in entries, "A slot source must also be in the channel's content.")
                    if slot.season is not None:
                        check(slot.entry.kind == EntryKind.series and slot.season >= 0,
                              "A season source needs a show and a nonnegative season number.")
                else:
                    check(slot.season is None, "Choose a show before choosing a season.")
                check(slot.filler != ProgramSlot.Filler.folder or (slot.fillerFolder or "") != "",
                      "Choose the slot's filler folder.")
        check(1 <= self.filler.clips <= 20 and 1 <= self.filler.minutes <= 15,
              "Filler breaks allow 1–20 clips or 1–15 minutes.")
        check(self.filler.fallbackItemID is None or self.filler.fallbackItemID > 0, "Choose a valid fallback clip.")

    @property
    def all_templates(self) -> list[DayTemplate]:
        """Swift `allTemplates`. Override keys isolate sequence/rotation cursors from recurring templates."""
        return self.templates + [override.day_template for override in self.overrides]

    def template(self, date: float, calendar: Calendar) -> DayTemplate | None:
        """Swift `template(on:calendar:)`."""
        key = ChannelProgramming.date_key(date, calendar)
        for override in self.overrides:
            if override.date == key:
                return override.day_template
        return next((template for template in self.templates if template.matches(date, calendar)), None)

    @staticmethod
    def date_key(date: float, calendar: Calendar) -> str:
        year, month, day = calendar.ymd(date)
        return f"{year:04d}-{month:02d}-{day:02d}"

    @staticmethod
    def valid_date(value: str) -> bool:
        parts = [number for number in (swift_int(part) for part in value.split("-") if part) if number is not None]
        if len(parts) != 3 or not (1 <= parts[0] <= 9999) or not (1 <= parts[1] <= 12) or not (1 <= parts[2] <= 31):
            return False
        if value != f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}":
            return False
        return _valid_gregorian_calendar_date(parts[0], parts[1], parts[2])

    @staticmethod
    def valid_month_day(value: str) -> bool:
        parts = [number for number in (swift_int(part) for part in value.split("-") if part) if number is not None]
        if len(parts) != 2 or value != f"{parts[0]:02d}-{parts[1]:02d}":
            return False
        if not (1 <= parts[0] <= 12) or not (1 <= parts[1] <= 31):
            return False
        return _valid_gregorian_calendar_date(2000, parts[0], parts[1])


_DAYS = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


def _valid_gregorian_calendar_date(year: int, month: int, day: int) -> bool:
    """Whether Foundation's Gregorian calendar keeps this date as written. It switches from the Julian calendar on
    1582-10-15, so 1582-10-05 through 1582-10-14 do not exist and earlier years use Julian leap years."""
    if (year, month, day) >= (1582, 10, 15):
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    elif (year, month, day) > (1582, 10, 4):
        return False
    else:
        leap = year % 4 == 0
    days = 29 if month == 2 and leap else _DAYS[month - 1]
    return day <= days
