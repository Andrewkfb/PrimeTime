"""Port of `Operations/TunerRoutes.swift` (partial).

TODO(wave 3): port `makeTunerRouter` and the tuner source routes served on the Unix socket.
"""
from __future__ import annotations

from enum import StrEnum


class TunerSourceAccess(StrEnum):
    """Whether the tuner can read an airing's source from Jellyfin."""

    unchecked = "unchecked"
    available = "available"
    missing = "missing"
    unavailable = "unavailable"
