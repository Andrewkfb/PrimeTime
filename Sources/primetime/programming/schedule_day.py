"""Port of `Programming/ScheduleDay.swift`, plus `Calendar`: the Swift `Calendar` arithmetic the scheduler uses,
rebuilt on `zoneinfo` (Python-only).

Times are Unix seconds (Swift `Int(date.timeIntervalSince1970)`). Every local computation goes through the
calendar's time zone, never UTC formatting, so days, slot times and weekdays follow DST like Swift's
`Calendar(identifier: .gregorian)` does.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from primetime.util import local_timezone

_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()


class Calendar:
    """A Gregorian calendar in one time zone (Swift `Calendar` with `timeZone` set)."""

    __slots__ = ("zone", "identifier")

    def __init__(self, zone: tzinfo, identifier: str | None = None):
        self.zone = zone
        #: Swift `calendar.timeZone.identifier`.
        self.identifier = identifier or getattr(zone, "key", None) or str(zone)

    @classmethod
    def current(cls) -> Calendar:
        """Swift `Calendar.current`: the process `TZ` (the image sets America/New_York)."""
        zone = local_timezone()
        key = getattr(zone, "key", None)
        if key is None:
            # The system zone without TZ: report its name the way Foundation does where we can.
            try:
                import os
                link = os.path.realpath("/etc/localtime")
                if "zoneinfo/" in link:
                    key = link.split("zoneinfo/", 1)[1]
                    zone = ZoneInfo(key)
            except Exception:  # noqa: BLE001
                key = None
        return cls(zone, key or "GMT")

    @classmethod
    def named(cls, identifier: str) -> Calendar:
        """Swift `TimeZone(identifier:)`."""
        return cls(ZoneInfo(identifier), identifier)

    @classmethod
    def gmt(cls, seconds_from_gmt: int = 0) -> Calendar:
        """Swift `TimeZone(secondsFromGMT:)`; its identifier is `GMT` (or `GMT+0100`)."""
        if seconds_from_gmt == 0:
            return cls(timezone.utc, "GMT")
        sign = "+" if seconds_from_gmt > 0 else "-"
        minutes = abs(seconds_from_gmt) // 60
        return cls(timezone(timedelta(seconds=seconds_from_gmt)), f"GMT{sign}{minutes // 60:02d}{minutes % 60:02d}")

    def __repr__(self) -> str:
        return f"Calendar({self.identifier})"

    # MARK: Instants and local wall times

    def local(self, time: float) -> datetime:
        """The local wall time of an instant (aware, in this zone)."""
        return datetime.fromtimestamp(math.floor(time), self.zone)

    def _offset(self, wall: datetime, fold: int) -> int:
        offset = wall.replace(fold=fold).utcoffset() if wall.tzinfo else None
        return int(offset.total_seconds()) if offset is not None else 0

    def _wall_seconds(self, year: int, month: int, day: int, hour: int, minute: int, second: int) -> int:
        """Seconds of a naive wall time counted from 1970-01-01T00:00 (no zone)."""
        return (date(year, month, day).toordinal() - _EPOCH_ORDINAL) * 86_400 + hour * 3600 + minute * 60 + second

    def _wall_of(self, time: int) -> int:
        local = self.local(time)
        return self._wall_seconds(local.year, local.month, local.day, local.hour, local.minute, local.second)

    def resolve(self, year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0,
                skipped: str = "nextTime") -> int:
        """The instant of a local wall time. A repeated time (fall back) resolves to its first occurrence. A skipped
        time (spring forward) resolves to the first instant after the gap (`nextTime`, Swift's matching policy for
        `date(bySettingHour:...)` and `startOfDay`) or keeps its distance from the gap's start (`preserve`, as
        `date(from:)` and `date(byAdding:)` do)."""
        wall = self._wall_seconds(year, month, day, hour, minute, second)
        aware = datetime(year, month, day, hour, minute, second, tzinfo=self.zone)
        before = self._offset(aware, 0)
        after = self._offset(aware, 1)
        candidates = sorted({wall - before, wall - after})
        for instant in candidates:
            if self._wall_of(instant) == wall:
                return instant
        # The wall time does not exist (a DST gap).
        if skipped == "preserve":
            return wall - before
        low, high = min(candidates), max(candidates)
        # The transition is the first instant whose wall time is past the requested one.
        while low < high:
            middle = (low + high) // 2
            if self._wall_of(middle) >= wall:
                high = middle
            else:
                low = middle + 1
        return low

    # MARK: Swift Calendar API

    def date_from(self, year: int, month: int = 1, day: int = 1, hour: int = 0, minute: int = 0,
                  second: int = 0) -> int:
        """Swift `calendar.date(from: DateComponents(year:month:day:hour:minute:second:))` for valid components."""
        return self.resolve(year, month, day, hour, minute, second, skipped="preserve")

    def start_of_day(self, time: float) -> int:
        """Swift `calendar.startOfDay(for:)`: the first instant of the local day."""
        local = self.local(time)
        return self.resolve(local.year, local.month, local.day)

    def adding_days(self, time: float, days: int) -> int:
        """Swift `calendar.date(byAdding: .day, value: days, to:)`: the same wall time `days` local days later."""
        local = self.local(time)
        moved = local.date() + timedelta(days=days)
        result = self.resolve(moved.year, moved.month, moved.day, local.hour, local.minute, local.second,
                              skipped="preserve")
        return result

    def adding_years(self, time: float, years: int) -> int:
        """Swift `calendar.date(byAdding: .year, value: years, to:)` (Feb 29 becomes Feb 28)."""
        local = self.local(time)
        year = local.year + years
        day = local.day
        if local.month == 2 and day == 29 and not _leap(year):
            day = 28
        return self.resolve(year, local.month, day, local.hour, local.minute, local.second, skipped="preserve")

    def setting_time(self, time: float, hour: int, minute: int, second: int = 0) -> int:
        """Swift `calendar.date(bySettingHour:minute:second:of:matchingPolicy: .nextTime, repeatedTimePolicy:
        .first, direction: .forward)` on that instant's local day."""
        local = self.local(time)
        return self.resolve(local.year, local.month, local.day, hour, minute, second, skipped="nextTime")

    def ymd(self, time: float) -> tuple[int, int, int]:
        """Swift `calendar.dateComponents([.year, .month, .day], from:)`."""
        local = self.local(time)
        return local.year, local.month, local.day

    def minute_second(self, time: float) -> tuple[int, int]:
        """Swift `calendar.dateComponents([.minute, .second], from:)`."""
        local = self.local(time)
        return local.minute, local.second

    def weekday(self, time: float) -> int:
        """Swift `calendar.component(.weekday, from:)`: Sunday = 1 ... Saturday = 7."""
        return self.local(time).isoweekday() % 7 + 1

    def month_day(self, time: float) -> tuple[int, int]:
        local = self.local(time)
        return local.month, local.day


def _leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def schedule_day(time: int, calendar: Calendar) -> str:
    """Swift `scheduleDay`: the calendar-local identity used by every daily seed. Never use UTC formatting here."""
    year, month, day = calendar.ymd(time)
    return f"{year:04d}-{month:02d}-{day:02d}"
