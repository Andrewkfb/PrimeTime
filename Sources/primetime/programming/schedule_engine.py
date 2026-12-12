"""Port of `Programming/ScheduleEngine.swift`: the deterministic scheduler for Simple and Programmed channels.

Resolved sources keep database access out of the scheduling loop. Every random choice is seeded. The cursor stored
with each airing (`ScheduleEngine.State`, sorted-key JSON) and the `fingerprint` are byte-identical to Swift's.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from primetime import swiftjson
from primetime.core.channels import OrderMode
from primetime.core.logos import stable_hash
from primetime.programming.channel_programming import ChannelProgramming, FillerSettings, ProgramSlot
from primetime.programming.playout_builder import AiringDraft, PlayoutBuilder
from primetime.programming.program_list import ExpansionContext, ProgramCandidate, ProgramList
from primetime.programming.schedule_day import Calendar, schedule_day
from primetime.programming.seeded_random import MASK64, SplitMix64, daily_seed, seeded_shuffle, u64
from primetime.swiftjson import json_field

if TYPE_CHECKING:
    from primetime.channels.channel_store import ChannelDraft
    from primetime.database.sqlite import Database

_INT_MAX = 2**63 - 1


def swift_has_prefix(text: str, prefix: str) -> bool:
    """Swift `String.hasPrefix`: compares Characters under canonical equivalence."""
    if text.isascii() and prefix.isascii():
        return text.startswith(prefix)
    a, b = unicodedata.normalize("NFD", text), unicodedata.normalize("NFD", prefix)
    if not a.startswith(b):
        return False
    # The prefix must end on a Character boundary.
    return len(a) == len(b) or unicodedata.combining(a[len(b)]) == 0


def _string_sort_key(value: str) -> str:
    return value if value.isascii() else unicodedata.normalize("NFC", value)


@dataclass
class State:
    """Swift `ScheduleEngine.State` (synthesized `Codable`: every non-optional key is required when decoding)."""

    positions: dict[str, int] = json_field(required=True, default_factory=dict)
    rotations: dict[str, int] = json_field(required=True, default_factory=dict)
    lastItem: int | None = None
    lastIndex: int = json_field(required=True, default=0)
    lastDay: str | None = None
    activeSlot: str | None = None
    activeDay: str | None = None
    consumed: int = json_field(required=True, default=0)
    slotBegan: int = json_field(required=True, default=0)
    activeGroup: str | None = None
    completed: dict[str, str] = json_field(required=True, default_factory=dict)
    #: Keep one rebuild's random starting point stable across incremental day forecasts.
    randomSeedStart: int | None = None
    #: Finish the current program and its break before applying an edit.
    commitThrough: int = json_field(required=True, default=0)

    @staticmethod
    def decode_cursor(text: str | None) -> State | None:
        """Swift `try? JSONDecoder().decode(State.self, from: Data(text.utf8))`."""
        if text is None:
            return None
        try:
            return swiftjson.decode(State, swiftjson.loads(text.encode("utf-8")))
        except swiftjson.DecodeError:
            return None

    def encoded(self) -> str:
        """`JSONEncoder` with `.sortedKeys`, as stored in `airings.cursor`."""
        return swiftjson.encode(self, sorted_keys=True)


def _keys(items: list[ProgramCandidate]) -> str:
    return ",".join(
        f"{c.item_id}:{c.duration}:{c.show_key}:{c.season if c.season is not None else -1}:"
        f"{c.episode if c.episode is not None else -1}:{c.release}:{c.part_key or ''}:"
        f"{c.part_number if c.part_number is not None else -1}:{c.block or ''}" for c in items)


@dataclass
class ScheduleEngine:
    channel_id: int
    config: ChannelProgramming
    simple_order: OrderMode
    programs: list[ProgramCandidate]
    sources: dict[str, list[ProgramCandidate]]
    folders: dict[str, list[ProgramCandidate]]
    fallback: ProgramCandidate | None = None
    calendar: Calendar = field(default_factory=Calendar.current)
    #: Some content uses a removed Watched filter or Date Watched sort with no saved result: keep the committed
    #: airings.
    needs_repair: bool = False

    State = State

    @staticmethod
    def load(channel_id: int, draft: ChannelDraft, db: Database, calendar: Calendar,
             context: ExpansionContext | None = None) -> ScheduleEngine:
        context = context or ExpansionContext(db)
        unrepaired_before = context.unrepaired
        follow = draft.followCollectionOrder
        programming = draft.programming
        everything = ProgramList.expand(draft.entries, db, follow_collection_order=follow, context=context)
        sources: dict[str, list[ProgramCandidate]] = {}
        for template in programming.all_templates:
            for slot in template.slots:
                items = (ProgramList.expand([slot.entry], db, follow_collection_order=follow, context=context)
                         if slot.entry is not None else everything)
                sources[template.id + "/" + slot.id] = [item for item in items
                                                        if slot.season is None or item.season == slot.season]
        folder_list = [programming.filler.folder] + [slot.fillerFolder for template in programming.all_templates
                                                     for slot in template.slots]
        paths: dict[str, str] = {}
        for path in folder_list:
            if path is not None:
                paths.setdefault(unicodedata.normalize("NFC", path), path)
        rows = [] if not paths and programming.filler.fallbackItemID is None else context.playable_rows()
        folders: dict[str, list[ProgramCandidate]] = {}
        for path in paths.values():
            prefix = path + ("" if path.endswith("/") else "/")
            folders[path] = [candidate for candidate in
                             (ProgramList.candidate(row) for row in rows
                              if swift_has_prefix(row.string("path") or "", prefix))
                             if candidate is not None]
        fallback_row = next((row for row in rows if row.int("id") == programming.filler.fallbackItemID), None)
        fallback = ProgramList.candidate(fallback_row) if fallback_row is not None else None
        return ScheduleEngine(channel_id=channel_id, config=programming, simple_order=draft.orderMode,
                              programs=everything, sources=sources, folders=folders, fallback=fallback,
                              calendar=calendar, needs_repair=context.unrepaired > unrepaired_before)

    @property
    def fingerprint(self) -> str:
        settings = swiftjson.encode(self.config, sorted_keys=True)
        text = (settings + self.simple_order.value + _keys(self.programs)
                + "".join(key + _keys(self.sources[key]) for key in sorted(self.sources, key=_string_sort_key))
                + "".join(key + _keys(self.folders[key]) for key in sorted(self.folders, key=_string_sort_key))
                + (_keys([self.fallback]) if self.fallback is not None else ""))
        return format(stable_hash(text), "x")

    def day(self, time: int) -> str:
        return schedule_day(time, self.calendar)

    def build(self, start: int, until: int, resume: AiringDraft | None, reset_start: bool = False) -> list[AiringDraft]:
        """Swift `build(from:until:resume:resetStart:)`."""
        if start >= until:
            return []
        config = self.config
        filler_settings = config.filler
        channel_id = self.channel_id
        state = (State.decode_cursor(resume.cursor) if resume is not None else None) or State()
        if state.lastItem is None and resume is not None and resume.airing_kind == "program":
            state.lastItem = resume.item_id
            state.lastIndex = resume.seq_index
            state.lastDay = resume.seq_day
        if reset_start and config.randomStart:
            state = State()
        output: list[AiringDraft] = []
        time = start
        source_template_id: str | None = None
        source_slot_id: str | None = None

        def stamp(begin: int, commit: int) -> None:
            state.commitThrough = commit
            text = state.encoded()
            for index in range(begin, len(output)):
                output[index].cursor = text

        def append(item: ProgramCandidate | None, duration: int, kind: str, group: str | None,
                   title: str | None = None, hidden: bool = False, trim: bool = False, loop: bool = False) -> None:
            nonlocal time
            if duration <= 0:
                return
            airing = AiringDraft(start=time, end=time + duration, item_id=item.item_id if item is not None else 0,
                                 seq_index=state.lastIndex, seq_day=state.lastDay)
            airing.airing_kind = kind
            airing.guide_group = group
            airing.guide_title = title
            airing.guide_hidden = hidden
            if trim or loop:
                airing.out_point = float((item.duration if item is not None else duration) if loop else duration)
            else:
                airing.out_point = None
            airing.loop = loop
            airing.source_template_id = source_template_id
            airing.source_slot_id = source_slot_id
            output.append(airing)
            time += duration

        def filler_order(items: list[ProgramCandidate], cursor: int) -> list[ProgramCandidate]:
            if filler_settings.order == FillerSettings.Order.shuffle:
                return seeded_shuffle(items, daily_seed(channel_id, self.day(time)) ^ u64(cursor // len(items)))
            return items

        def gap(end: int, filler: bool, folder: str | None, group: str | None, title: str | None = None) -> None:
            if end <= time:
                return
            begin = len(output)
            items = self.folders.get(folder, []) if folder is not None else []
            attempts = 0
            while filler and items and time < end:
                key = "filler:" + (folder or "")
                cursor = state.positions.get(key, 0)
                item = filler_order(items, cursor)[cursor % len(items)]
                state.positions[key] = cursor + 1
                remaining = end - time
                if item.duration <= remaining or filler_settings.trim:
                    append(item, min(item.duration, remaining), "filler", group, title, hidden=True,
                           trim=item.duration > remaining)
                    attempts = 0
                else:
                    attempts += 1
                    if attempts >= len(items):
                        break
            if time < end:
                if filler and self.fallback is not None:
                    append(self.fallback, end - time, "fallback", group, title, hidden=True, loop=True)
                else:
                    append(None, end - time, "offAir", group, title, hidden=group is not None)
            stamp(begin, time)

        def break_clips(folder: str | None, limit: int, group: str, title: str | None) -> None:
            if folder is None or time >= limit:
                return
            begin = len(output)
            items = self.folders.get(folder, [])
            if filler_settings.amount == FillerSettings.Amount.minutes:
                gap(min(limit, time + filler_settings.minutes * 60), True, folder, group, title)
            elif items:
                for _ in range(filler_settings.clips):
                    if time >= limit:
                        continue
                    key = "filler:" + folder
                    cursor = state.positions.get(key, 0)
                    item = filler_order(items, cursor)[cursor % len(items)]
                    state.positions[key] = cursor + 1
                    if item.duration > limit - time and not filler_settings.trim:
                        break
                    append(item, min(item.duration, limit - time), "filler", group, title, hidden=True,
                           trim=item.duration > limit - time)
            elif self.fallback is not None:
                append(self.fallback, min(limit - time, self.fallback.duration * filler_settings.clips), "fallback",
                       group, title, hidden=True, loop=True)
            stamp(begin, time)

        def padding(folder: str | None, limit: int, group: str, title: str | None) -> None:
            setting = filler_settings.padding
            if setting == FillerSettings.Padding.off:
                return
            minutes = {FillerSettings.Padding.halfHour: 30, FillerSettings.Padding.hour: 60,
                       FillerSettings.Padding.quarterHour: 15}[setting]
            minute, second = self.calendar.minute_second(time)
            seconds = (minute % minutes) * 60 + second
            if seconds > 0:
                gap(min(limit, time + minutes * 60 - seconds), True, folder, group, title)

        def emit(unit: list[ProgramCandidate], limit: int | None, slot: ProgramSlot | None, key: str) -> None:
            begin = len(output)
            block = slot is not None and slot.guide == ProgramSlot.Guide.block
            group = key + ":" + self.day(time) if block else f"program:{channel_id}:{time}"
            title = slot.title if block and slot is not None else None
            filler_none = slot is not None and slot.filler == ProgramSlot.Filler.none
            if filler_none:
                folder = None
            elif slot is not None and slot.filler == ProgramSlot.Filler.folder:
                folder = slot.fillerFolder
            else:
                folder = filler_settings.folder
            hard_end = limit if limit is not None else _INT_MAX // 2
            unit_duration = sum(item.duration for item in unit)
            if filler_settings.placement != FillerSettings.Placement.after:
                break_clips(folder, max(time, hard_end - unit_duration), group, title)
                if not filler_none:
                    padding(folder, max(time, hard_end - unit_duration), group, title)
            for item in unit:
                if time >= hard_end:
                    continue
                duration = min(item.duration, hard_end - time)
                state.lastItem = item.item_id
                append(item, duration, "program", group, title,
                       hidden=slot is not None and slot.guide == ProgramSlot.Guide.hidden, trim=duration < item.duration)
            if filler_settings.placement != FillerSettings.Placement.before:
                break_clips(folder, hard_end, group, title)
            if filler_settings.placement == FillerSettings.Placement.after and not filler_none:
                padding(folder, hard_end, group, title)
            stamp(begin, time)

        if config.mode == ChannelProgramming.Mode.simple:
            ordered = ProgramList.order(self.programs, self.simple_order)
            builder = PlayoutBuilder(channel_id=channel_id, mode=self.simple_order, programs=ordered,
                                     calendar=self.calendar, keep_parts_together=config.keepPartsTogether,
                                     random_start=config.randomStart)
            if not self.programs:
                gap(until, True, filler_settings.folder, None)
                return output
            while time < until:
                prior = (AiringDraft(start=time, end=time, item_id=state.lastItem, seq_index=state.lastIndex,
                                     seq_day=state.lastDay) if state.lastItem is not None else None)
                built = builder.build(time, time + 1, resume=prior)
                if not built:
                    break
                upcoming = built[0]
                item = next((c for c in self.programs if c.item_id == upcoming.item_id), None)
                if item is None:
                    break
                unit = [item]
                if config.keepPartsTogether and item.part_key is not None:
                    part = item.part_key
                    sequence = builder.sequence(upcoming.seq_day)
                    unit = []
                    for candidate in sequence[upcoming.seq_index:]:
                        if candidate.part_key != part:
                            break
                        unit.append(candidate)
                state.lastIndex = upcoming.seq_index + len(unit) - 1
                state.lastDay = upcoming.seq_day
                emit(unit, None, None, "simple")
            return output

        if config.randomStart and state.randomSeedStart is None:
            state.randomSeedStart = start
        calendar = self.calendar
        date = calendar.start_of_day(start)
        while date < until:
            tomorrow = calendar.adding_days(date, 1)
            day_start, day_end = date, tomorrow
            day_key = self.day(day_start)
            template = config.template(date, calendar)
            if template is None:
                gap(day_end, False, None, None)
                date = tomorrow
                continue
            slots = (seeded_shuffle(template.slots, daily_seed(channel_id, day_key)) if config.shuffleSlots
                     else template.slots)

            def scheduled(minute: int, day: int = date) -> int:
                return calendar.setting_time(day, minute // 60, minute % 60, 0)

            for index, slot in enumerate(slots):
                key = template.id + "/" + slot.id
                if state.completed.get(key) == day_key:
                    continue
                if config.shuffleSlots:
                    next_time = day_end
                else:
                    following = next((s.startMinute for s in slots[index + 1:] if s.startMinute is not None), None)
                    next_time = scheduled(following) if following is not None else day_end
                if config.shuffleSlots:
                    planned = time
                else:
                    planned = scheduled(slot.startMinute) if slot.startMinute is not None else time
                resuming = state.activeSlot == key and state.activeDay == day_key
                if not resuming and next_time <= start and planned < start:
                    continue
                if (not resuming and planned < time and slot.startMinute is not None and slot.skipIfLate
                        and planned >= start):
                    continue
                if planned > time:
                    gap(planned, False, None, None)
                if time >= day_end:
                    break
                source_template_id = template.id
                source_slot_id = slot.id
                if not resuming:
                    state.activeSlot = key
                    state.activeDay = day_key
                    state.consumed = 0
                    state.slotBegan = time
                    state.activeGroup = None
                items = self.sources.get(key, [])
                if slot.rotation != ProgramSlot.Rotation.mix:
                    groups = ProgramList.show_groups(items)
                    if slot.rotation == ProgramSlot.Rotation.shuffled and groups:
                        groups = seeded_shuffle(groups, stable_hash(key) ^ u64(state.rotations.get(key, 0) // len(groups)))
                    if groups:
                        active = state.activeGroup
                        group = (next((g for g in groups if g and g[0].show_key == active), None)
                                 if active is not None else None)
                        if group is not None:
                            items = group
                        else:
                            items = groups[state.rotations.get(key, 0) % len(groups)]
                            state.activeGroup = items[0].show_key if items else None
                            state.rotations[key] = state.rotations.get(key, 0) + 1
                order = slot.order
                if order == ProgramSlot.Order.inOrder:
                    items = ProgramList.order(items, OrderMode.releaseDate)
                elif order == ProgramSlot.Order.seasonEpisode:
                    items = ProgramList.order(items, OrderMode.seasonEpisode)
                elif order == ProgramSlot.Order.show:
                    items = ProgramList.order(items, OrderMode.show)
                elif order == ProgramSlot.Order.season:
                    items = ProgramList.order(items, OrderMode.season)
                elif order == ProgramSlot.Order.miniMarathon:
                    items = ProgramList.order(items, OrderMode.miniMarathon)
                elif order == ProgramSlot.Order.shuffleShows:
                    items = [c for g in ProgramList.show_groups(items) for c in g]
                keep_parts = config.keepPartsTogether or slot.amount == ProgramSlot.Amount.episodeParts
                units = ProgramList.play_units(items, keep_parts=keep_parts)
                position_key = key + (":" + state.activeGroup if state.activeGroup is not None else "")
                if config.randomStart and position_key not in state.positions and units:
                    seed_start = state.randomSeedStart if state.randomSeedStart is not None else start
                    rng = SplitMix64(stable_hash(position_key) ^ u64(max(0, seed_start)))
                    state.positions[position_key] = rng.next_below(len(units))
                amount = slot.amount
                if amount == ProgramSlot.Amount.duration:
                    deadline: int | None = state.slotBegan + slot.minutes * 60
                elif amount == ProgramSlot.Amount.untilNext:
                    deadline = max(time, next_time)
                else:
                    deadline = None
                if amount in (ProgramSlot.Amount.one, ProgramSlot.Amount.episodeParts):
                    target = 1
                elif amount == ProgramSlot.Amount.count:
                    target = slot.count
                elif amount == ProgramSlot.Amount.all:
                    target = len(units)
                else:
                    target = _INT_MAX
                while (units and state.consumed < target and (deadline is None or time < deadline)
                       and time < day_end):
                    selected: list[ProgramCandidate] | None = None
                    for _ in range(slot.discardAttempts + 1):
                        cursor = state.positions.get(position_key, 0)
                        unit_index = cursor % len(units)
                        seed = stable_hash(position_key) ^ u64(channel_id)
                        ordering = units
                        if order == ProgramSlot.Order.shuffle:
                            ordering = seeded_shuffle(units, (seed + u64(cursor // len(units))) & MASK64)
                        if order == ProgramSlot.Order.shuffleShows:
                            shows = seeded_shuffle(ProgramList.show_groups(items),
                                                   (seed + u64(cursor // len(units))) & MASK64)
                            ordering = ProgramList.play_units([c for g in shows for c in g], keep_parts=keep_parts)
                        if order == ProgramSlot.Order.random:
                            unit_index = SplitMix64((seed + u64(cursor)) & MASK64).next_below(len(units))
                        unit = ordering[unit_index]
                        state.positions[position_key] = cursor + 1
                        if deadline is None or slot.trim or sum(c.duration for c in unit) <= deadline - time:
                            selected = unit
                            break
                    if selected is None:
                        break
                    state.consumed += 1
                    state.lastIndex = state.positions.get(position_key, 1) - 1
                    state.lastDay = day_key
                    emit(selected, deadline, slot, key)
                if deadline is not None and time < deadline and slot.tail != ProgramSlot.Tail.next:
                    if slot.filler == ProgramSlot.Filler.none:
                        folder = None
                    elif slot.filler == ProgramSlot.Filler.folder:
                        folder = slot.fillerFolder
                    else:
                        folder = filler_settings.folder
                    block = slot.guide == ProgramSlot.Guide.block
                    gap(deadline, slot.tail == ProgramSlot.Tail.filler and slot.filler != ProgramSlot.Filler.none,
                        folder, key + ":" + day_key if block else (output[-1].guide_group if output else None),
                        slot.title if block else None)
                state.activeSlot = None
                state.activeGroup = None
                state.completed[key] = day_key
                if output:
                    stamp(len(output) - 1, time)
                source_template_id = None
                source_slot_id = None
            gap(day_end, False, None, None)
            date = tomorrow
        return output
