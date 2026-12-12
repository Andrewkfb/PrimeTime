"""Small helpers shared by the whole server (Python-only module)."""
from __future__ import annotations

import gc
import os
import re
import time
from datetime import datetime, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Unicode White_Space, which Swift's `CharacterSet.whitespacesAndNewlines` covers. Python's `str.strip()` also
# strips U+001C–U+001F, which Swift keeps.
WHITESPACE_AND_NEWLINES = (
    "\u0009\u000a\u000b\u000c\u000d \u0085  "
    "           "
    "    　"
)

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_SWIFT_INT = re.compile(r"[+-]?[0-9]+\Z", re.ASCII)


def release_memory() -> None:
    """A full garbage collection, run after a large job (a library sync or a playout refresh). Python only.

    PERFORMANCE: the jobs leave no reference cycles worth collecting; the point is that a full collection also empties
    the interpreter's free lists (tuples, lists, dicts, floats). Their cached objects otherwise stay scattered
    through the memory the job used and keep Python from returning it to the system between jobs."""
    gc.collect()


def iso_now() -> str:
    """Swift `isoNow()` / `ISO8601DateFormatter().string(from: Date())`: UTC, whole seconds, `Z`."""
    return iso8601(time.time())


def iso8601(seconds: float) -> str:
    """`ISO8601DateFormatter` for a Unix time: fractional seconds are truncated."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(seconds // 1)))


def iso8601_datetime(value: datetime) -> str:
    """An aware or naive (taken as UTC) datetime in `ISO8601DateFormatter` form."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def same_jellyfin_id(a: str, b: str) -> bool:
    """Swift `sameJellyfinID` (Providers/JellyfinSetupClient.swift): Jellyfin IDs with or without dashes, any case."""
    return a.replace("-", "").lower() == b.replace("-", "").lower()


def trim_whitespace(value: str) -> str:
    """Swift `trimmingCharacters(in: .whitespacesAndNewlines)`."""
    return value.strip(WHITESPACE_AND_NEWLINES)


def swift_int(text: str | None) -> int | None:
    """Swift `Int(String)`: optional sign and ASCII digits only, within Int64; otherwise None."""
    if text is None or not _SWIFT_INT.match(text):
        return None
    value = int(text)
    return value if _INT64_MIN <= value <= _INT64_MAX else None


def local_timezone() -> tzinfo:
    """Swift `TimeZone.current`: the process `TZ` (the image sets `America/New_York`), else the system zone."""
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo or timezone.utc


class URLComponents:
    """The parts of Swift `URLComponents(string:)` that PrimeTime checks. `parse` returns None where Swift's
    initializer fails. Optional parts are None when absent and "" when present but empty (`http://nas?` has an
    empty query), as in Swift."""

    __slots__ = ("scheme", "user", "password", "host", "port", "path", "query", "fragment", "port_text")

    def __init__(self) -> None:
        self.scheme: str | None = None
        self.user: str | None = None
        self.password: str | None = None
        self.host: str | None = None
        self.port: int | None = None
        self.port_text: str | None = None
        self.path = ""
        self.query: str | None = None
        self.fragment: str | None = None

    _SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*\Z")
    _HOST_FORBIDDEN = re.compile(r"[\x00-\x20\x7f<>\"{}|\\^`\[\]/?#@:]")

    @classmethod
    def parse(cls, value: str) -> URLComponents | None:
        parts = cls()
        rest = value
        colon = rest.find(":")
        if colon > 0 and cls._SCHEME.match(rest[:colon]):
            parts.scheme = rest[:colon]
            rest = rest[colon + 1:]
        hash_index = rest.find("#")
        if hash_index >= 0:
            parts.fragment = rest[hash_index + 1:]
            rest = rest[:hash_index]
        question = rest.find("?")
        if question >= 0:
            parts.query = rest[question + 1:]
            rest = rest[:question]
        if rest.startswith("//"):
            rest = rest[2:]
            slash = rest.find("/")
            authority, rest = (rest, "") if slash < 0 else (rest[:slash], rest[slash:])
            if "@" in authority:
                userinfo, authority = authority.rsplit("@", 1)
                user, has_password, password = userinfo.partition(":")
                parts.user = user
                parts.password = password if has_password else None
            if authority.startswith("["):
                end = authority.find("]")
                if end < 0:
                    return None
                parts.host = authority[:end + 1]
                port_part = authority[end + 1:]
                if port_part and not port_part.startswith(":"):
                    return None
                port_part = port_part[1:] if port_part else None
            else:
                host, has_port, port_part_text = authority.partition(":")
                parts.host = host
                port_part = port_part_text if has_port else None
                if cls._HOST_FORBIDDEN.search(host) or not cls._valid_escapes(host):
                    return None
            if port_part:
                if not port_part.isascii() or not port_part.isdigit():
                    return None
                parts.port = int(port_part)
                parts.port_text = port_part
        elif parts.scheme is None and value and not value[0].isalpha() and value[0] not in "/.":
            return None  # e.g. a leading space
        parts.path = rest
        return parts

    @staticmethod
    def _valid_escapes(text: str) -> bool:
        return re.search(r"%(?![0-9A-Fa-f]{2})", text) is None
