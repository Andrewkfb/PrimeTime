"""Port of `Programming/SeededRandom.swift`: SplitMix64, the daily seed and the seeded Fisher–Yates shuffle.

Python ints do not wrap, so every step is masked to 64 bits to match Swift's `&+`, `&*` and `UInt64`.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from primetime.core.logos import stable_hash

T = TypeVar("T")

MASK64 = 0xFFFF_FFFF_FFFF_FFFF


def u64(value: int) -> int:
    """Swift `UInt64(value)`, which traps on a negative or too-large value."""
    if value < 0 or value > MASK64:
        raise OverflowError("Not enough bits to represent the passed value")
    return value


class SplitMix64:
    """SplitMix64: a tiny PRNG whose output is identical on every platform, so a channel's shuffle for a given
    day never changes across restarts. Never use the system RNG or `random.shuffle` for scheduling."""

    __slots__ = ("_state",)

    def __init__(self, seed: int):
        self._state = seed & MASK64

    def next(self) -> int:
        self._state = (self._state + 0x9E37_79B9_7F4A_7C15) & MASK64
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58_476D_1CE4_E5B9) & MASK64
        z = ((z ^ (z >> 27)) * 0x94D0_49BB_1331_11EB) & MASK64
        return z ^ (z >> 31)

    def next_below(self, bound: int) -> int:
        """Swift `next(below:)`: a uniform value in `0..<bound` (rejection sampling, so no modulo bias)."""
        if bound <= 0:
            raise ValueError("precondition failed: bound > 0")
        limit = MASK64 - MASK64 % bound
        while True:
            value = self.next()
            if value < limit:
                return value % bound


def daily_seed(channel_id: int, day: str) -> int:
    """Swift `dailySeed(channelID:day:)`: the seed for a channel's Random order on one local day (`yyyy-MM-dd`)."""
    return stable_hash(f"primetime:{channel_id}:{day}")


def seeded_shuffle(values: Sequence[T], seed: int) -> list[T]:
    """Swift `seededShuffle`: Fisher–Yates with a deterministic generator, in Swift's swap order."""
    result = list(values)
    generator = SplitMix64(seed)
    if len(result) <= 1:
        return result
    for index in range(len(result) - 1, 0, -1):
        other = generator.next_below(index + 1)
        result[index], result[other] = result[other], result[index]
    return result
