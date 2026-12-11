"""Port of `Channels/XMLTV.swift`: renders the guide as XMLTV (https://wiki.xmltv.org/index.php/XMLTVFormat) for other
players and EPG tools. Guide data only: PrimeTime does not generate streams, so there are no playable channel URLs
here."""
from __future__ import annotations

import math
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
        out = '<?xml version="1.0" encoding="UTF-8"?>\n'
        out += '<tv generator-info-name="PrimeTime">\n'
        for entry in guide.channels:
            channel = entry.channel
            out += f'  <channel id="{XMLTV.attribute(XMLTV.channel_id(channel.id))}">\n'
            out += f"    <display-name>{XMLTV.text(channel.name)}</display-name>\n"
            out += f"    <display-name>{channel.number}</display-name>\n"
            icon = XMLTV._absolute(channel.logoURL, base_url)
            if icon is not None:
                out += f'    <icon src="{XMLTV.attribute(icon)}"/>\n'
            out += "  </channel>\n"
        for entry in guide.channels:
            for airing in entry.airings:
                if airing.end > airing.start:
                    out += XMLTV._programme(airing, entry.channel, base_url)
        return out + "</tv>\n"

    @staticmethod
    def _programme(airing: Airing, channel: ChannelSummary, base_url: str | None) -> str:
        out = (f'  <programme start="{XMLTV.time(airing.start)}" stop="{XMLTV.time(airing.end)}" '
               f'channel="{XMLTV.attribute(XMLTV.channel_id(channel.id))}">\n')
        out += f"    <title>{XMLTV.text(airing.title)}</title>\n"
        if airing.subtitle:
            out += f"    <sub-title>{XMLTV.text(airing.subtitle)}</sub-title>\n"
        if airing.overview:
            out += f"    <desc>{XMLTV.text(airing.overview)}</desc>\n"
        category = XMLTV._category(airing)
        if category is not None:
            out += f"    <category>{category}</category>\n"
        if airing.imageURL is not None:
            url = XMLTV._absolute(airing.imageURL, base_url)
            if url is not None:
                out += f'    <icon src="{XMLTV.attribute(url)}"/>\n'
        if airing.year is not None and airing.year > 0:
            out += f"    <date>{airing.year}</date>\n"
        season, episode = airing.seasonNumber, airing.episodeNumber
        if airing.kind == "episode" and season is not None and episode is not None and season >= 0 and episode > 0:
            out += f'    <episode-num system="xmltv_ns">{season - 1 if season > 0 else 0}.{episode - 1}.</episode-num>\n'
            out += f'    <episode-num system="onscreen">S{season}E{episode}</episode-num>\n'
        if airing.officialRating:
            out += f"    <rating><value>{XMLTV.text(airing.officialRating)}</value></rating>\n"
        return out + "  </programme>\n"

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
        out = []
        for scalar in value:
            code = ord(scalar)
            if code in (0x9, 0xA, 0xD) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF:
                out.append({"&": "&amp;", "<": "&lt;", ">": "&gt;"}.get(scalar, scalar))
        return "".join(out)

    @staticmethod
    def attribute(value: str) -> str:
        return XMLTV.text(value).replace('"', "&quot;").replace("'", "&apos;")
