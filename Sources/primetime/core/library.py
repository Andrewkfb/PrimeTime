"""Port of `PrimeTimeCore/Library.swift`."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MediaLibrary:
    id: str
    name: str
    kind: str | None
