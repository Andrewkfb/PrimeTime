"""Port of `Programming/PlayoutBuilder.swift`: airing drafts and the back-to-back builder for Simple channels."""
from __future__ import annotations

from dataclasses import dataclass

from primetime.core.channels import OrderMode
from primetime.programming.program_list import ProgramCandidate, ProgramList
from primetime.programming.schedule_day import Calendar, schedule_day
from primetime.programming.seeded_random import SplitMix64, daily_seed, seeded_shuffle, u64


@dataclass(eq=False)
class AiringDraft:
    """An airing before it's stored. Times are Unix seconds (UTC)."""

    start: int
    end: int
    item_id: int
    #: Position in the sequence it came from, so a rebuild can continue after it.
    seq_index: int
    #: The local day whose shuffle it came from (Random only).
    seq_day: str | None
    airing_kind: str = "program"
    in_point: float = 0.0
    out_point: float | None = None
    guide_group: str | None = None
    guide_title: str | None = None
    guide_hidden: bool = False
    loop: bool = False
    cursor: str | None = None
    # Preview-only provenance. Not persisted or included in TV/guide payloads.
    source_template_id: str | None = None
    source_slot_id: str | None = None
    preserved_in_preview: bool = False

    def __eq__(self, other: object) -> bool:
        # Equality is the persisted playout contract; admin-only annotations aren't scheduling state.
        if not isinstance(other, AiringDraft):
            return NotImplemented
        return (self.start == other.start and self.end == other.end and self.item_id == other.item_id
                and self.seq_index == other.seq_index and self.seq_day == other.seq_day
                and self.airing_kind == other.airing_kind and self.in_point == other.in_point
                and self.out_point == other.out_point and self.guide_group == other.guide_group
                and self.guide_title == other.guide_title and self.guide_hidden == other.guide_hidden
                and self.loop == other.loop and self.cursor == other.cursor)

    __hash__ = None  # type: ignore[assignment]


@dataclass
class PlayoutBuilder:
    """Lays programs back to back. Sequential modes cycle through one list; Random takes a fresh seeded shuffle at
    the start of each local day. Deterministic for the same inputs."""

    channel_id: int
    mode: OrderMode
    #: Already ordered for the mode (natural order for Random).
    programs: list[ProgramCandidate]
    calendar: Calendar
    keep_parts_together: bool = True
    random_start: bool = False

    horizon = 7 * 86_400

    def day(self, time: int) -> str:
        """Swift `day(of:)`."""
        return schedule_day(time, self.calendar)

    def sequence(self, day: str | None) -> list[ProgramCandidate]:
        units = ProgramList.play_units(self.programs, keep_parts=self.keep_parts_together)
        if self.mode != OrderMode.random or day is None:
            return [item for unit in units for item in unit]
        # Shuffle units, so a collection followed in its own order moves as one block. Without blocks every unit is
        # one program and the shuffle is the same as shuffling the programs.
        shuffled = seeded_shuffle(units, daily_seed(self.channel_id, day))
        return [item for unit in shuffled for item in unit]

    def build(self, start: int, until: int, resume: AiringDraft | None) -> list[AiringDraft]:
        """Swift `build(from:until:resume:)`: builds from `start` until an airing ends at or after `until`,
        continuing after `resume` (the last airing kept) when given."""
        if not self.programs or start >= until:
            return []
        time = start
        current_day = self.day(time) if self.mode == OrderMode.random else None
        items = self.sequence(current_day)
        index = 0
        if self.random_start and resume is None:
            units = ProgramList.play_units(items, keep_parts=self.keep_parts_together)
            rng = SplitMix64(daily_seed(self.channel_id, self.day(start)) ^ u64(max(0, start)))
            index = sum(len(unit) for unit in units[:rng.next_below(len(units))])
        elif resume is not None:
            if self.mode != OrderMode.random or resume.seq_day == current_day:
                # Continue after the same item if it's still in the list; otherwise after the same position.
                position = next((i for i, item in enumerate(items) if item.item_id == resume.item_id), None)
                index = position + 1 if position is not None else resume.seq_index + 1
        result: list[AiringDraft] = []
        while time < until:
            if self.mode == OrderMode.random:
                today = self.day(time)
                if today != current_day:
                    current_day = today
                    items = self.sequence(today)
                    index = 0
            position = index % len(items)
            program = items[position]
            result.append(AiringDraft(start=time, end=time + program.duration, item_id=program.item_id,
                                      seq_index=position, seq_day=current_day))
            time += program.duration
            index = position + 1
        return result

    @staticmethod
    def half_hour(time: int) -> int:
        """Swift `halfHour(before:)`: new channels start at the current half hour, so the guide reads naturally.
        Swift's `%` truncates toward zero."""
        return time - _swift_remainder(time, 1800)


def _swift_remainder(value: int, divisor: int) -> int:
    remainder = abs(value) % abs(divisor)
    return -remainder if value < 0 else remainder

