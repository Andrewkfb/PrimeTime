"""Swift `String` and Foundation text behavior the rule engine and collections depend on (Python-only module).

Checked against Swift 6.3 (`swiftc`, macOS Foundation):

- `String` `==` and `<` use canonical equivalence: strings compare by the Unicode scalars of their NFC forms
  (`"Å" < "B"` is false, `"e\\u0301" == "é"`). `string_key` gives that key; ASCII is returned as is.
- `lowercased()` is the full default mapping without Python's final-sigma rule (`"ΟΔΟΣ"` → `"οδοσ"`).
- `contains(_:)` and `hasPrefix(_:)` match whole `Character`s (extended grapheme clusters) under canonical
  equivalence: `"q\\u0301x".contains("q")` and `"e\\u0301x".hasPrefix("e")` are false.
- `Character.isLetter` is the first scalar's Alphabetic property; `isWhitespace` its White_Space property.
- `Double(String)` accepts decimal and lowercase-`0x` hexadecimal floats, `inf`/`infinity`/`nan` in any case and
  `nan()`, with an optional sign; no whitespace or underscores (`" 5"`, `"1_0"` and `"0X10"` are nil).
- `rounded()` rounds half away from zero.
- `localizedCaseInsensitiveContains` is case-folded (`"Straße"` contains `"SS"`) but diacritic-sensitive.
- `localizedCaseInsensitiveCompare` is ICU collation: spaces, then punctuation, symbols, digits and letters, with
  accents as a secondary difference and case ignored. `localized_compare_key` approximates it (suggestion lists only).

Grapheme clusters follow UAX #29's extended rules, simplified: Prepend and Indic conjunct rules are left out and
Extend, SpacingMark and Extended_Pictographic come from general categories and code point ranges.
"""
from __future__ import annotations

import math
import re
import unicodedata

from primetime.util import WHITESPACE_AND_NEWLINES

#: Swift `CharacterSet.whitespaces`: General Category Zs and tab.
WHITESPACES = "\t                　"


def trim_whitespaces(value: str) -> str:
    """`trimmingCharacters(in: .whitespaces)`."""
    return value.strip(WHITESPACES)


# MARK: Normalization, case and ordering


def nfc(value: str) -> str:
    return value if value.isascii() else unicodedata.normalize("NFC", value)


def string_key(value: str) -> str:
    """A key whose Python ordering and equality match Swift `String` `<` and `==`."""
    return nfc(value)


def swift_lower(value: str) -> str:
    """Swift `lowercased()`."""
    if value.isascii():
        return value.lower()
    return value.replace("Σ", "σ").lower()


def swift_upper(value: str) -> str:
    """Swift `uppercased()`."""
    return value.upper()


# MARK: Grapheme clusters

_CONTROL_CATEGORIES = {"Cc", "Zl", "Zp", "Cs"}


def _is_control(ch: str) -> bool:
    if ch in "\r\n":
        return True
    category = unicodedata.category(ch)
    if category in _CONTROL_CATEGORIES:
        return True
    return category == "Cf" and ch not in "‌‍" and not 0xE0020 <= ord(ch) <= 0xE007F


def _is_extend(ch: str) -> bool:
    """Grapheme_Extend, ZWJ and SpacingMark (all join the previous character)."""
    code = ord(ch)
    if code == 0x200C or code == 0x200D or 0xFE00 <= code <= 0xFE0F or 0x1F3FB <= code <= 0x1F3FF \
            or 0xE0020 <= code <= 0xE007F or 0xFF9E <= code <= 0xFF9F or 0xE0100 <= code <= 0xE01EF:
        return True
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def _is_pictographic(ch: str) -> bool:
    code = ord(ch)
    return (0x1F000 <= code <= 0x1FAFF or 0x2600 <= code <= 0x27BF or 0x2300 <= code <= 0x23FF
            or 0x2190 <= code <= 0x21FF or 0x2B00 <= code <= 0x2BFF
            or code in (0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299))


def _is_regional(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _hangul(ch: str) -> str | None:
    code = ord(ch)
    if 0x1100 <= code <= 0x115F or 0xA960 <= code <= 0xA97C:
        return "L"
    if 0x1160 <= code <= 0x11A7 or 0xD7B0 <= code <= 0xD7C6:
        return "V"
    if 0x11A8 <= code <= 0x11FF or 0xD7CB <= code <= 0xD7FB:
        return "T"
    if 0xAC00 <= code <= 0xD7A3:
        return "LV" if (code - 0xAC00) % 28 == 0 else "LVT"
    return None


def is_boundary(text: str, index: int) -> bool:
    """Whether a `Character` (extended grapheme cluster) boundary falls before `text[index]`."""
    if index <= 0 or index >= len(text):
        return True
    previous, current = text[index - 1], text[index]
    if previous == "\r" and current == "\n":
        return False
    if _is_control(previous) or _is_control(current):
        return True
    left, right = _hangul(previous), _hangul(current)
    if left and right:
        if left == "L" and right in ("L", "V", "LV", "LVT"):
            return False
        if left in ("LV", "V") and right in ("V", "T"):
            return False
        if left in ("LVT", "T") and right == "T":
            return False
    if _is_extend(current):
        return False
    if previous == "‍" and _is_pictographic(current):
        back = index - 2
        while back >= 0 and _is_extend(text[back]) and text[back] != "‍":
            back -= 1
        if back >= 0 and _is_pictographic(text[back]):
            return False
    if _is_regional(previous) and _is_regional(current):
        count = 0
        back = index - 1
        while back >= 0 and _is_regional(text[back]):
            count += 1
            back -= 1
        return count % 2 == 0
    return True


def graphemes(text: str) -> list[str]:
    """`Array(string)`: the string's `Character`s."""
    if text.isascii() and "\r\n" not in text:
        return list(text)
    result: list[str] = []
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text) or is_boundary(text, index):
            result.append(text[start:index])
            start = index
    return result


def character_count(text: str) -> int:
    """`string.count`."""
    return len(graphemes(text))


def drop_first(text: str, count: int = 1) -> str:
    """`String(string.dropFirst(count))`."""
    return "".join(graphemes(text)[count:])


def prefix(text: str, count: int) -> str:
    """`String(string.prefix(count))`."""
    return "".join(graphemes(text)[:count])


# MARK: Character properties

_ALPHABETIC_SYMBOLS = ((0x24B6, 0x24E9), (0x1F130, 0x1F149), (0x1F150, 0x1F169), (0x1F170, 0x1F189))


def is_letter(character: str) -> bool:
    """`Character.isLetter`: the first scalar is Alphabetic (letters, letter numbers such as Ⅻ, circled letters,
    and the vowel signs Unicode lists as Other_Alphabetic, approximated here by name and the Thai/Lao vowels)."""
    if not character:
        return False
    first = character[0]
    if first.isalpha():
        return True
    category = unicodedata.category(first)
    if category == "Nl":
        return True
    code = ord(first)
    if any(low <= code <= high for low, high in _ALPHABETIC_SYMBOLS):
        return True
    if category in ("Mn", "Mc"):
        return "VOWEL SIGN" in unicodedata.name(first, "") or code in _THAI_LAO_VOWELS
    return False


_THAI_LAO_VOWELS = {0x0E31, *range(0x0E34, 0x0E3B), 0x0E4D, 0x0EB1, *range(0x0EB4, 0x0EBA), 0x0EBB, 0x0EBC, 0x0ECD}


def is_whitespace(character: str) -> bool:
    """`Character.isWhitespace`: the first scalar has the White_Space property."""
    return bool(character) and character[0] in WHITESPACE_AND_NEWLINES


# MARK: Searching


def contains(text: str, other: str) -> bool:
    """Swift `String.contains(_:)` (whole `Character`s, canonical equivalence)."""
    if not other:
        return True
    if text.isascii() and other.isascii() and "\r\n" not in text:
        return other in text
    haystack, needle = nfc(text), nfc(other)
    start = haystack.find(needle)
    while start >= 0:
        end = start + len(needle)
        if is_boundary(haystack, start) and is_boundary(haystack, end):
            return True
        start = haystack.find(needle, start + 1)
    return False


def has_prefix(text: str, other: str) -> bool:
    """Swift `String.hasPrefix(_:)`."""
    if not other:
        return True
    if text.isascii() and other.isascii():
        return text.startswith(other) and (len(text) == len(other) or text[len(other) - 1:len(other) + 1] != "\r\n")
    haystack, needle = nfc(text), nfc(other)
    return haystack.startswith(needle) and is_boundary(haystack, len(needle))


def _folded(value: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", value).casefold())


def localized_case_insensitive_contains(text: str, other: str) -> bool:
    """Foundation `localizedCaseInsensitiveContains(_:)`."""
    if text.isascii() and other.isascii():
        return other.lower() in text.lower()
    return contains(_folded(text), _folded(other))


# ICU root collation order of ASCII punctuation and symbols.
_PUNCTUATION_ORDER = "_-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$"
_EXPANSIONS = {"æ": "ae", "œ": "oe", "ß": "ss", "ø": "o", "ł": "l", "đ": "d", "ħ": "h", "ı": "i", "ŀ": "l", "ŧ": "t",
               "ĳ": "ij", "ﬁ": "fi", "ﬂ": "fl"}


def localized_compare_key(value: str) -> tuple[tuple[tuple[int, int], ...], tuple[int, ...]]:
    """An approximation of `localizedCaseInsensitiveCompare` (ICU collation, case-insensitive): a primary key of
    (class, weight) per character and a secondary key of accents. Equal keys compare `.orderedSame`."""
    primary: list[tuple[int, int]] = []
    secondary: list[int] = []
    for ch in unicodedata.normalize("NFD", value):
        category = unicodedata.category(ch)
        if category in ("Mn", "Me"):
            if secondary:
                secondary[-1] = secondary[-1] * 1024 + ord(ch) % 1024
            continue
        if category in ("Cc", "Cf"):
            continue
        lowered = ch.lower()
        accent = 0
        if lowered in _EXPANSIONS:
            # Ligatures that only fold (ß, ﬁ) tie with their letters; æ and œ follow "ae" and "oe"; stroked
            # letters (ø, ł) sort after every combining accent.
            accent = 0 if lowered in ("ß", "ĳ", "ﬁ", "ﬂ") else 1 if lowered in ("æ", "œ") else 2048
            for letter in _EXPANSIONS[lowered]:
                primary.append((5, ord(letter)))
                secondary.append(accent)
            continue
        if ch in WHITESPACE_AND_NEWLINES or category == "Zs":
            weight = (0, ord(ch))
        elif ch in _PUNCTUATION_ORDER:
            weight = (1, _PUNCTUATION_ORDER.index(ch))
        elif category.startswith("P"):
            weight = (2, ord(ch))
        elif category.startswith("S"):
            weight = (3, ord(ch))
        elif category == "Nd":
            weight = (4, unicodedata.digit(ch, 0))
        else:
            weight = (5, ord(lowered[0]))
        primary.append(weight)
        secondary.append(accent)
    return tuple(primary), tuple(secondary)


# MARK: Numbers

_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z", re.ASCII)
_HEXADECIMAL = re.compile(r"([+-]?)0x((?:[0-9a-fA-F]+\.?[0-9a-fA-F]*|\.[0-9a-fA-F]+)(?:[pP][+-]?[0-9]+)?)\Z", re.ASCII)
_SPECIAL = re.compile(r"([+-]?)(inf|infinity|nan|nan\(\))\Z", re.ASCII | re.IGNORECASE)


def swift_double(text: str) -> float | None:
    """Swift `Double(String)`, or None where it fails."""
    if _DECIMAL.match(text):
        return float(text)
    match = _HEXADECIMAL.match(text)
    if match:
        body = match.group(2)
        if "p" not in body and "P" not in body:
            body += "p0"
        try:
            value = float.fromhex("0x" + body)
        except OverflowError:
            value = math.inf
        return -value if match.group(1) == "-" else value
    match = _SPECIAL.match(text)
    if match:
        if match.group(2).lower().startswith("nan"):
            return math.nan
        return -math.inf if match.group(1) == "-" else math.inf
    return None


def swift_round(value: float) -> float:
    """Swift `Double.rounded()`: to the nearest integer, halves away from zero."""
    if not math.isfinite(value):
        return value
    magnitude = abs(value)
    whole = math.floor(magnitude)
    if magnitude - whole >= 0.5:
        whole += 1
    return math.copysign(whole, value)


def int_from_double(value: float) -> int:
    """Swift `Int(Double)`: truncates toward zero; Swift traps outside Int64, which raises OverflowError here."""
    if not math.isfinite(value) or not -(2.0**63) <= value < 2.0**63:
        raise OverflowError("Double value cannot be converted to Int because it is outside the representable range")
    return int(value)


def describe_double(value: float) -> str:
    """Swift `String(Double)` / `Double.description` for values below 2^53 in magnitude."""
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    text = repr(value)
    if "e" in text:
        mantissa, exponent = text.split("e")
        sign = exponent[0] if exponent[0] in "+-" else "+"
        digits = exponent.lstrip("+-").rjust(2, "0")
        return f"{mantissa}e{sign}{digits}"
    return text


def last_path_component(path: str) -> str:
    """`(path as NSString).lastPathComponent`."""
    if not path:
        return ""
    stripped = path.rstrip("/")
    if not stripped:
        return "/"
    return stripped.rsplit("/", 1)[-1]
