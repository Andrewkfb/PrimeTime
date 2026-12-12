"""Port of `Channels/XMLTV.swift`: renders the guide as XMLTV (https://wiki.xmltv.org/index.php/XMLTVFormat) for other
players and EPG tools. Guide data only: PrimeTime does not generate streams, so there are no playable channel URLs
here."""
from __future__ import annotations

import math
import re
import time as _time
from collections.abc import Callable
from datetime import datetime

from primetime.core.channels import Airing, ChannelSummary, GuideResponse


def _trunc_div(a: int, b: int) -> int:
    """Swift integer `/` (truncates toward zero)."""
    quotient = abs(a) // abs(b)
    return quotient if (a >= 0) == (b >= 0) else -quotient


def _trunc_mod(a: int, b: int) -> int:
    """Swift integer `%` (sign of the dividend)."""
    return a - _trunc_div(a, b) * b


class XMLTV:
    @staticmethod
    def channel_id(id: int) -> str:  # noqa: A002 - Swift label
        """Channel IDs are stable across renumbering."""
        return f"primetime.{id}"

    @staticmethod
    def render(guide: GuideResponse, base_url: str | None) -> str:
        return b"".join(XMLTV.render_chunks(guide, base_url)).decode("utf-8")

    @staticmethod
    def render_chunks(guide: GuideResponse, base_url: str | None) -> list[bytes]:
        """`render` as UTF-8 chunks (one per channel's programmes), so a week-long guide is never held as one
        string as well as its bytes."""
        out = ['<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="PrimeTime">\n']
        append = out.append
        for entry in guide.channels:
            channel = entry.channel
            append(f'  <channel id="{XMLTV.attribute(XMLTV.channel_id(channel.id))}">\n'
                   f"    <display-name>{XMLTV.text(channel.name)}</display-name>\n"
                   f"    <display-name>{channel.number}</display-name>\n")
            icon = XMLTV._absolute(channel.logoURL, base_url)
            if icon is not None:
                append(f'    <icon src="{XMLTV.attribute(icon)}"/>\n')
            append("  </channel>\n")
        chunks = ["".join(out).encode("utf-8")]
        times: dict[datetime, str] = {}
        for entry in guide.channels:
            out.clear()
            channel_attribute = XMLTV.attribute(XMLTV.channel_id(entry.channel.id))
            for airing in entry.airings:
                if airing.end > airing.start:
                    XMLTV._programme(airing, channel_attribute, base_url, append, times)
            if out:
                chunks.append("".join(out).encode("utf-8"))
        chunks.append(b"</tv>\n")
        return chunks

    @staticmethod
    def _programme(airing: Airing, channel_attribute: str, base_url: str | None, append: Callable[[str], None],
                   times: dict[datetime, str]) -> None:
        start = times.get(airing.start)
        if start is None:
            start = times[airing.start] = XMLTV.time(airing.start)
        stop = times.get(airing.end)
        if stop is None:
            stop = times[airing.end] = XMLTV.time(airing.end)
        append(f'  <programme start="{start}" stop="{stop}" channel="{channel_attribute}">\n'
               f"    <title>{XMLTV.text(airing.title)}</title>\n")
        if airing.subtitle:
            append(f"    <sub-title>{XMLTV.text(airing.subtitle)}</sub-title>\n")
        if airing.overview:
            append(f"    <desc>{XMLTV.text(airing.overview)}</desc>\n")
        category = XMLTV._category(airing)
        if category is not None:
            append(f"    <category>{category}</category>\n")
        if airing.imageURL is not None:
            url = XMLTV._absolute(airing.imageURL, base_url)
            if url is not None:
                append(f'    <icon src="{XMLTV.attribute(url)}"/>\n')
        if airing.year is not None and airing.year > 0:
            append(f"    <date>{airing.year}</date>\n")
        season, episode = airing.seasonNumber, airing.episodeNumber
        if airing.kind == "episode" and season is not None and episode is not None and season >= 0 and episode > 0:
            append(f'    <episode-num system="xmltv_ns">{season - 1 if season > 0 else 0}.{episode - 1}.</episode-num>\n'
                   f'    <episode-num system="onscreen">S{season}E{episode}</episode-num>\n')
        if airing.officialRating:
            append(f"    <rating><value>{XMLTV.text(airing.officialRating)}</value></rating>\n")
        append("  </programme>\n")

    @staticmethod
    def _category(airing: Airing) -> str | None:
        if (airing.airingKind or "program") in ("filler", "fallback", "offAir"):
            return None
        return {"movie": "Movie", "episode": "Series", "video": "Video"}.get(airing.kind)

    @staticmethod
    def time(date: datetime | float) -> str:
        """`YYYYMMDDHHMMSS +0000`, always UTC so Linux and macOS agree."""
        interval = date.timestamp() if isinstance(date, datetime) else float(date)
        seconds = int(math.floor(interval))
        if 0 <= seconds < 253_402_300_800:  # 1970 through 9999: the same digits as the civil-from-days path.
            return _time.strftime("%Y%m%d%H%M%S +0000", _time.gmtime(seconds))
        days = int(math.floor(float(seconds) / 86_400))
        second_of_day = seconds - days * 86_400
        # Civil-from-days (Howard Hinnant), with Swift's truncating division.
        z = days + 719_468
        era = _trunc_div(z if z >= 0 else z - 146_096, 146_097)
        day_of_era = z - era * 146_097
        year_of_era = _trunc_div(day_of_era - _trunc_div(day_of_era, 1_460) + _trunc_div(day_of_era, 36_524)
                                 - _trunc_div(day_of_era, 146_096), 365)
        day_of_year = day_of_era - (365 * year_of_era + _trunc_div(year_of_era, 4) - _trunc_div(year_of_era, 100))
        mp = _trunc_div(5 * day_of_year + 2, 153)
        day = day_of_year - _trunc_div(153 * mp + 2, 5) + 1
        month = mp + 3 if mp < 10 else mp - 9
        year = year_of_era + era * 400 + (1 if month <= 2 else 0)

        def pad(value: int, width: int) -> str:
            # SWIFT-PARITY: counts the minus sign as a digit, like `String(value).count`.
            digits = str(value)
            return "0" * max(0, width - len(digits)) + digits

        return (pad(year, 4) + pad(month, 2) + pad(day, 2) + pad(_trunc_div(second_of_day, 3600), 2)
                + pad(_trunc_div(_trunc_mod(second_of_day, 3600), 60), 2) + pad(_trunc_mod(second_of_day, 60), 2)
                + " +0000")

    @staticmethod
    def _absolute(url: str | None, base_url: str | None) -> str | None:
        if not url:
            return None
        if url.startswith("http://") or url.startswith("https://"):
            return url
        if base_url is None or not url.startswith("/"):
            return None
        return base_url + url

    @staticmethod
    def text(value: str) -> str:
        """Escapes text content and drops characters XML 1.0 forbids."""
        if _FORBIDDEN.search(value) is not None:
            value = _FORBIDDEN.sub("", value)
        if "&" in value:
            value = value.replace("&", "&amp;")
        if "<" in value:
            value = value.replace("<", "&lt;")
        if ">" in value:
            value = value.replace(">", "&gt;")
        return value

    @staticmethod
    def attribute(value: str) -> str:
        value = XMLTV.text(value)
        if '"' in value:
            value = value.replace('"', "&quot;")
        if "'" in value:
            value = value.replace("'", "&apos;")
        return value


#: Characters XML 1.0 does not allow: controls other than tab, newline and return, surrogates, U+FFFE and U+FFFF.
_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
