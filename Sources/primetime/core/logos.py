"""Port of `PrimeTimeCore/Logos.swift`: `stableHash` and the generated channel logo.

Also holds the Swift `String`/`Character` helpers the channel code needs (Python-only): Swift counts and slices
strings by grapheme cluster (`Character`), not by code point.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import ClassVar

_MASK = 0xFFFF_FFFF_FFFF_FFFF


def stable_hash(text: str) -> int:
    """Swift `stableHash`: FNV-1a 64 over UTF-8, for stable seeds and colors (Swift's `Hasher` is randomized per
    process)."""
    value = 0xCBF2_9CE4_8422_2325
    for byte in text.encode("utf-8", "surrogatepass"):
        value ^= byte
        value = (value * 0x0000_0100_0000_01B3) & _MASK
    return value


# MARK: Swift Character helpers

def _is_extend(code: int, category: str) -> bool:
    return (category in ("Mn", "Me", "Mc") or code == 0x200D or 0xFE00 <= code <= 0xFE0F
            or 0x1F3FB <= code <= 0x1F3FF or 0xE0020 <= code <= 0xE007F or 0xE0100 <= code <= 0xE01EF)


def _is_regional(code: int) -> bool:
    return 0x1F1E6 <= code <= 0x1F1FF


def _hangul(code: int) -> str | None:
    if 0x1100 <= code <= 0x115F or 0xA960 <= code <= 0xA97C:
        return "L"
    if 0x1160 <= code <= 0x11A7 or 0xD7B0 <= code <= 0xD7C6:
        return "V"
    if 0x11A8 <= code <= 0x11FF or 0xD7CB <= code <= 0xD7FB:
        return "T"
    if 0xAC00 <= code <= 0xD7A3:
        return "LV" if (code - 0xAC00) % 28 == 0 else "LVT"
    return None


def characters(text: str) -> Iterator[str]:
    """Swift `String` iteration: extended grapheme clusters (UAX #29). Covers CR LF, combining marks, ZWJ emoji
    sequences, emoji modifiers, variation selectors, regional-indicator flags and Hangul syllables; rarer rules
    (prepend characters, Indic conjuncts) are approximated."""
    cluster = ""
    previous = 0
    regional_run = 0
    after_zwj = False
    for char in text:
        code = ord(char)
        category = unicodedata.category(char)
        join = False
        if cluster:
            if previous == 0x0D and code == 0x0A:
                join = True
            elif previous in (0x0A, 0x0D) or unicodedata.category(chr(previous)) in ("Cc", "Zl", "Zp"):
                join = False
            elif category in ("Cc", "Zl", "Zp") or code in (0x0A, 0x0D):
                join = False
            elif _is_extend(code, category):
                join = True
            elif after_zwj and (category == "So" or 0x1F000 <= code <= 0x1FAFF):
                join = True
            elif _is_regional(code) and _is_regional(previous) and regional_run % 2 == 1:
                join = True
            else:
                before, current = _hangul(previous), _hangul(code)
                if before and current:
                    join = ((before == "L" and current in ("L", "V", "LV", "LVT"))
                            or (before in ("LV", "V") and current in ("V", "T"))
                            or (before in ("LVT", "T") and current == "T"))
        if cluster and not join:
            yield cluster
            cluster = ""
        cluster += char
        regional_run = regional_run + 1 if _is_regional(code) else 0
        after_zwj = code == 0x200D
        previous = code
    if cluster:
        yield cluster


def character_count(text: str) -> int:
    """Swift `String.count`."""
    if text.isascii() and "\r\n" not in text:
        return len(text)
    return sum(1 for _ in characters(text))


def character_prefix(text: str, count: int) -> str:
    """Swift `String(text.prefix(count))`."""
    if text.isascii() and "\r\n" not in text:
        return text[:count]
    result = []
    for index, cluster in enumerate(characters(text)):
        if index >= count:
            break
        result.append(cluster)
    return "".join(result)


def is_letter(character: str) -> bool:
    """Swift `Character.isLetter`: the first scalar has the Unicode Alphabetic property."""
    first = character[0]
    return first.isalpha() or unicodedata.category(first) == "Nl" or (
        unicodedata.category(first) in ("Mn", "Mc", "So") and "LETTER" in unicodedata.name(first, ""))


def is_number(character: str) -> bool:
    """Swift `Character.isNumber`: the first scalar has a Numeric_Type."""
    return character[0].isnumeric()


def swift_uppercased(text: str) -> str:
    """Swift `String.uppercased()`: full, context-free Unicode case mapping."""
    return "".join(char.upper() for char in text)


def swift_lowercased(text: str) -> str:
    """Swift `String.lowercased()`: full Unicode case mapping without Python's final-sigma context rule."""
    return "".join(char.lower() for char in text)


@dataclass
class GeneratedLogo:
    """The logo a channel gets when none is uploaded or linked: initials and the number on a color picked
    from the name. PrimeTime serves it as SVG. Construct with `GeneratedLogo.make(number, name)`."""

    palette: ClassVar[list[str]] = ["#2f5bd3", "#b4472c", "#2e7d4f", "#7b3fb0", "#a26200", "#1f7a8c", "#a8325e",
                                    "#4d5b6b"]

    number: int
    #: Up to two letters or digits.
    initials: str
    #: `#rrggbb`.
    color: str

    @classmethod
    def make(cls, number: int, name: str) -> GeneratedLogo:
        """Swift `GeneratedLogo(number:name:)`."""
        letters = []
        for word in _split_on_spaces(name):
            found = next((c for c in word if is_letter(c) or is_number(c)), None)
            if found is not None:
                letters.append(found)
            if len(letters) == 2:
                break
        initials = swift_uppercased("".join(letters))
        color = cls.palette[stable_hash(name) % len(cls.palette)]
        return cls(number=number, initials=initials, color=color)


def _split_on_spaces(text: str) -> list[list[str]]:
    """Swift `text.split(separator: " ")`: words as lists of Characters, empty words omitted."""
    words: list[list[str]] = []
    current: list[str] = []
    for character in characters(text):
        if character == " ":
            if current:
                words.append(current)
            current = []
        else:
            current.append(character)
    if current:
        words.append(current)
    return words
