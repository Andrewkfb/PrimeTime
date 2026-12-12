"""Port of `Sync/VideoGroups.swift`: natural filename order and path-derived video group placement.

Also holds the `NSString` path helpers (`lastPathComponent`, `pathExtension`, ...) the sync and library code use.
"""
from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from primetime.providers.library_provider import ProviderLibrary

# MARK: NSString path helpers


def last_path_component(path: str) -> str:
    """`(path as NSString).lastPathComponent`: trailing slashes ignored, `/` stays `/`."""
    stripped = path.rstrip("/")
    if not stripped:
        return "/" if path else ""
    return stripped.rsplit("/", 1)[-1]


def path_extension(path: str) -> str:
    """`(path as NSString).pathExtension`: the text after the last dot of the last component, "" when the
    component starts with its only dot or ends with a dot."""
    name = last_path_component(path)
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1:
        return ""
    return name[dot + 1:]


def deleting_path_extension(path: str) -> str:
    """`(path as NSString).deletingPathExtension`."""
    stripped = path.rstrip("/") or path
    extension = path_extension(stripped)
    if not extension:
        return stripped
    return stripped[:-(len(extension) + 1)]


def deleting_last_path_component(path: str) -> str:
    """`(path as NSString).deletingLastPathComponent`: "Sub/01.mp4" -> "Sub", "x" -> "", "/x" -> "/"."""
    stripped = path.rstrip("/")
    if not stripped:
        return "/" if path.startswith("/") else ""
    slash = stripped.rfind("/")
    if slash < 0:
        return ""
    if slash == 0:
        return "/"
    return stripped[:slash].rstrip("/") or "/"


# MARK: Natural order


def _is_ascii_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def natural_compare(lhs: str, rhs: str) -> int:
    """Swift `naturalCompare`: -1, 0 or 1. Compares names the way people number files ("2 Intro" before
    "10 Outro"), ignoring case; exact ties fall back to plain string order."""
    left, right = lhs.lower(), rhs.lower()
    i = j = 0
    while i < len(left) and j < len(right):
        l, r = left[i], right[j]
        if _is_ascii_digit(l) and _is_ascii_digit(r):
            i_end = i
            while i_end < len(left) and _is_ascii_digit(left[i_end]):
                i_end += 1
            j_end = j
            while j_end < len(right) and _is_ascii_digit(right[j_end]):
                j_end += 1
            left_number = left[i:i_end].lstrip("0")
            right_number = right[j:j_end].lstrip("0")
            if len(left_number) != len(right_number):
                return -1 if len(left_number) < len(right_number) else 1
            if left_number != right_number:
                return -1 if left_number < right_number else 1
            i, j = i_end, j_end
        else:
            if l != r:
                return -1 if l < r else 1
            i += 1
            j += 1
    left_empty, right_empty = i >= len(left), j >= len(right)
    if left_empty and right_empty:
        return -1 if lhs < rhs else (0 if lhs == rhs else 1)
    return -1 if left_empty else 1


def natural_less(lhs: str, rhs: str) -> bool:
    return natural_compare(lhs, rhs) < 0


#: A sort key for `sorted(..., key=natural_key)` (Swift `sorted(by: naturalLess)`).
natural_key = functools.cmp_to_key(natural_compare)


# MARK: Placement


@dataclass
class VideoGroupPlacement:
    """Where a video belongs: each top-level folder of a video library is a group, with deeper subfolders merged
    into it. Videos directly in a library folder form a group named after the library."""

    name: str
    #: Absolute folder path of the group; its identity across syncs.
    path: str
    #: The video's path below the group folder, e.g. "Sub Folder/01 Intro.mp4".
    relative_path: str


def video_group_placement(path: str, library: ProviderLibrary) -> VideoGroupPlacement | None:
    locations = [location[:-1] if location.endswith("/") else location for location in library.locations]
    locations = sorted((location for location in locations if path.startswith(location + "/")),
                       key=len, reverse=True)
    if not locations:
        return None
    location = locations[0]
    components = [part for part in path[len(location) + 1:].split("/") if part]
    if not components:
        return None
    file = components[-1]
    if len(components) == 1:
        name = library.name if len(library.locations) == 1 else last_path_component(location)
        return VideoGroupPlacement(name=name, path=location, relative_path=file)
    folder = components[0]
    return VideoGroupPlacement(name=folder, path=location + "/" + folder, relative_path="/".join(components[1:]))


def video_group_order(relative_paths: list[str]) -> list[str]:
    """Filename order within a group, falling back to the subfolder path for identical names."""

    def compare(lhs: str, rhs: str) -> int:
        order = natural_compare(last_path_component(lhs), last_path_component(rhs))
        if order == 0:
            return -1 if natural_less(lhs, rhs) else (1 if natural_less(rhs, lhs) else 0)
        return order

    return sorted(relative_paths, key=functools.cmp_to_key(compare))
