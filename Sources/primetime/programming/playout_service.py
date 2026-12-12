"""Port of `Programming/PlayoutService.swift`: owns the `airings` table.

Saving changed programming rebuilds after the current airing and its break; a sync or the nightly job rebuilds only
channels whose program list changed and extends the rest. The Swift actor becomes a re-entrant lock: one playout
operation runs at a time.
"""
from __future__ import annotations

import copy
import threading
import time as _time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from primetime.core.channels import OrderMode
from primetime.core.logos import stable_hash
from primetime.programming.channel_programming import ChannelProgramming
from primetime.programming.playout_builder import AiringDraft, PlayoutBuilder
from primetime.programming.program_list import ChannelEntry, ExpansionContext, ProgramList
from primetime.programming.schedule_day import Calendar, schedule_day
from primetime.programming.schedule_engine import ScheduleEngine, State
from primetime.util import release_memory

if TYPE_CHECKING:
    from primetime.channels.channel_store import ChannelDraft
    from primetime.channels.schedule_timeline import ScheduleTimeline
    from primetime.channels.channel_routes import PreviewRequest
    from primetime.database.sqlite import Database, Row


def _as_seconds(value: float | datetime) -> float:
    return value.timestamp() if isinstance(value, datetime) else float(value)


class PlayoutService:
    """Swift `PlayoutService`. `now` returns the current time as Unix seconds (or an aware datetime)."""

    #: Airings that ended longer ago than this are pruned (live rewind only reaches into today).
    retention = 36 * 3600

    def __init__(self, db: Database, calendar: Calendar | None = None,
                 now: Callable[[], float | datetime] | None = None):
        self.db = db
        self.calendar = calendar or Calendar.current()
        self._now = now or _time.time
        self._lock = threading.RLock()

    def now(self) -> float:
        """Swift `now().timeIntervalSince1970`."""
        return _as_seconds(self._now())

    @property
    def _now_seconds(self) -> int:
        return int(self.now())

    def builder(self, channel_id: int, mode: OrderMode, entries: list[ChannelEntry], follow: bool = True,
                context: ExpansionContext | None = None) -> PlayoutBuilder:
        ordered = ProgramList.order(ProgramList.expand(entries, self.db, follow_collection_order=follow,
                                                       context=context), mode)
        return PlayoutBuilder(channel_id=channel_id, mode=mode, programs=ordered, calendar=self.calendar)

    def _channel_engine(self, channel_id: int, context: ExpansionContext | None = None) -> ScheduleEngine | None:
        from primetime.channels.channel_store import ChannelStore
        draft = ChannelStore(self.db).draft(channel_id)
        if draft is None:
            return None
        return ScheduleEngine.load(channel_id, draft, self.db, self.calendar, context=context)

    @staticmethod
    def hash(builder: PlayoutBuilder) -> str:
        text = builder.mode.value + ":" + ",".join(
            f"{c.item_id}/{c.duration}" + (f"/{c.block}" if c.block is not None else "") for c in builder.programs)
        return format(stable_hash(text), "x")

    def today(self) -> str:
        with self._lock:
            return schedule_day(self._now_seconds, self.calendar)

    # MARK: Rebuilding

    def save_channel(self, id: int, draft: ChannelDraft, updated_at: str) -> None:  # noqa: A002 - Swift label
        from primetime.channels.channel_store import ChannelStore
        with self._lock:
            store = ChannelStore(self.db)

            def body() -> None:
                previous = store.draft(id)
                previous_overrides = previous.programming.overrides if previous is not None else None
                saved = store.update(id, draft, now=updated_at)
                engine = ScheduleEngine.load(id, saved, self.db, self.calendar)
                if engine.needs_repair:
                    return
                fingerprint = engine.fingerprint
                if self._stored_fingerprint(id) == fingerprint:
                    return
                self._replace_future_airings(id, engine, fingerprint,
                                             reset_start=previous_overrides == saved.programming.overrides)

            self.db.transaction(body)

    def rebuild(self, channel_id: int | None = None, context: ExpansionContext | None = None,
                reset_start: bool = True, *, channel_ids: list[int] | None = None) -> None:
        """Swift `rebuild(channelID:context:resetStart:)`: replaces everything after the current airing (the
        current airing keeps playing). With `channel_ids` it is Swift `rebuild(channelIDs:)`: the channels that use
        a PrimeTime collection, after it was saved or deleted, sharing one expansion context."""
        with self._lock:
            if channel_ids is not None:
                shared = ExpansionContext(self.db)
                for item in channel_ids:
                    self.rebuild(item, context=shared)
                return
            assert channel_id is not None
            engine = self._channel_engine(channel_id, context)
            if engine is None or engine.needs_repair:
                return
            self.db.transaction(lambda: self._replace_future_airings(channel_id, engine, engine.fingerprint,
                                                                     reset_start=reset_start))

    def _replace_future_airings(self, channel_id: int, engine: ScheduleEngine, fingerprint: str,
                                reset_start: bool) -> None:
        """The caller holds the database transaction for this replacement."""
        now = self._now_seconds
        rows = self.db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? AND end > ? "
                             "ORDER BY start DESC LIMIT 1", channel_id, now, now)
        current = PlayoutService.draft(rows[0]) if rows else None
        state = State.decode_cursor(current.cursor) if current is not None else None
        off_air = current is not None and current.airing_kind == "offAir"
        preserve = now if off_air else max(now, (state.commitThrough if state is not None else 0) - 1)
        if off_air:
            self.db.run("UPDATE airings SET end = ? WHERE channel_id = ? AND start <= ? AND end > ?", now, channel_id,
                        now, now)
        self.db.run("DELETE FROM airings WHERE channel_id = ? AND start > ?", channel_id, preserve)
        resume = self._last_airing(channel_id)
        start = max(resume.end if resume is not None else 0, PlayoutBuilder.half_hour(now))
        self._insert(engine.build(start, now + PlayoutBuilder.horizon, resume=resume, reset_start=reset_start),
                     channel_id)
        self.db.run("UPDATE channels SET program_hash = ? WHERE id = ?", fingerprint, channel_id)

    def _stored_fingerprint(self, channel_id: int) -> str | None:
        rows = self.db.query("SELECT program_hash FROM channels WHERE id = ?", channel_id)
        return rows[0].string("program_hash") if rows else None

    def refresh(self, channel_id: int, context: ExpansionContext | None = None) -> None:
        """Extends the playout to the 7-day horizon, or rebuilds it when the program list changed."""
        with self._lock:
            # Unrepaired retired settings: neither rebuild nor extend from a partial program list.
            engine = self._channel_engine(channel_id, context)
            if engine is None or engine.needs_repair:
                return
            stored = self._stored_fingerprint(channel_id)
            now = self._now_seconds
            last = self._last_airing(channel_id) if stored == engine.fingerprint else None
            if last is None or last.end <= now:
                self.rebuild(channel_id, context=context)
                return

            def body() -> None:
                self._insert(engine.build(last.end, now + PlayoutBuilder.horizon, resume=last), channel_id)
                self.db.run("DELETE FROM airings WHERE channel_id = ? AND end < ?", channel_id, now - self.retention)

            self.db.transaction(body)

    def refresh_all(self) -> None:
        """After a sync or at 3:00 AM. One rule index serves every channel."""
        try:
            with self._lock:
                context = ExpansionContext(self.db)
                for row in self.db.query("SELECT id FROM channels ORDER BY number"):
                    self.refresh(row.int("id"), context=context)  # type: ignore[arg-type]
        finally:
            context = None
            release_memory()

    def _last_airing(self, channel_id: int) -> AiringDraft | None:
        rows = self.db.query("SELECT * FROM airings WHERE channel_id = ? ORDER BY start DESC LIMIT 1", channel_id)
        return PlayoutService.draft(rows[0]) if rows else None

    @staticmethod
    def draft(row: Row) -> AiringDraft:
        value = AiringDraft(start=row.int("start"), end=row.int("end"),  # type: ignore[arg-type]
                            item_id=row.int("item_id") or 0, seq_index=row.int("seq_index"),  # type: ignore[arg-type]
                            seq_day=row.string("seq_day"))
        value.airing_kind = row.string("airing_kind") or "program"
        in_point = row.double("in_point")
        value.in_point = in_point if in_point is not None else 0.0
        value.out_point = row.double("out_point")
        value.guide_group = row.string("guide_group")
        value.guide_title = row.string("guide_title")
        value.guide_hidden = row.bool("guide_hidden") or False
        value.loop = row.bool("loop") or False
        value.cursor = row.string("cursor")
        return value

    def _insert(self, drafts: list[AiringDraft], channel_id: int) -> None:
        for draft in drafts:
            self.db.run("""
                INSERT INTO airings (channel_id, start, end, item_id, seq_index, seq_day, airing_kind, in_point, out_point,
                  guide_group, guide_title, guide_hidden, loop, cursor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, channel_id, draft.start, draft.end, None if draft.item_id == 0 else draft.item_id,
                        draft.seq_index, draft.seq_day, draft.airing_kind, float(draft.in_point), draft.out_point,
                        draft.guide_group, draft.guide_title, int(draft.guide_hidden), int(draft.loop), draft.cursor)

    # MARK: Previews

    def preview(self, channel_id: int | None, mode: OrderMode, entries: list[ChannelEntry], follow: bool = True,
                programming: ChannelProgramming | None = None, date: float | datetime | None = None,
                count: int = 10) -> list[AiringDraft]:
        """The next airings an unsaved draft would produce, starting where a save would rebuild from. Raises
        `ChannelValidationError`."""
        from primetime.channels.channel_store import ChannelDraft, ChannelStore, ChannelValidationError
        with self._lock:
            now = self._now_seconds
            programming = copy.deepcopy(programming) if programming is not None else ChannelProgramming()
            programming.validate(entries, mode)
            draft = ChannelDraft(name="Preview", orderMode=mode, entries=entries, followCollectionOrder=follow,
                                 programming=programming)
            calendar = self.calendar
            engine = ScheduleEngine.load(channel_id if channel_id is not None else 0, draft, self.db, calendar)
            selected_start = calendar.start_of_day(_as_seconds(date)) if date is not None else None
            today = calendar.start_of_day(self.now())
            if selected_start is not None and selected_start > calendar.adding_years(today, 1):
                raise ChannelValidationError("Preview dates can be up to one year ahead.")
            saved = ChannelStore(self.db).draft(channel_id) if channel_id is not None else None
            overrides_changed = saved is None or saved.programming.overrides != programming.overrides
            resume: AiringDraft | None = None
            kept: list[AiringDraft] = []
            # Forecast an upcoming date from the same preserved cursor a save will use.
            # Starting the selected day with an empty cursor would show the wrong episodes.
            if (selected_start is None or selected_start >= today) and channel_id is not None:
                rows = self.db.query("SELECT * FROM airings WHERE channel_id = ? AND start <= ? "
                                     "ORDER BY start DESC LIMIT 1", channel_id, now)
                if rows:
                    airing = PlayoutService.draft(rows[0])
                    state = State.decode_cursor(airing.cursor)
                    if airing.airing_kind == "offAir":
                        airing.end = min(airing.end, now)
                    elif airing.end > now:
                        kept = [PlayoutService.draft(row) for row in self.db.query(
                            "SELECT * FROM airings WHERE channel_id = ? AND end > ? AND start < ? ORDER BY start",
                            channel_id, now, max(airing.end, state.commitThrough if state is not None else 0))]
                        for item in kept:
                            item.preserved_in_preview = True
                        airing = kept[-1] if kept else airing
                    resume = airing
            selected_seconds = selected_start
            if resume is not None:
                start = max(resume.end, PlayoutBuilder.half_hour(now))
            elif selected_seconds is not None:
                start = selected_seconds
            else:
                start = PlayoutBuilder.half_hour(now)
            end = calendar.adding_days(selected_start, 1) if selected_start is not None else start + 86_400

            def selected(airing: AiringDraft) -> bool:
                return selected_seconds is None or (airing.end > selected_seconds and airing.start < end)

            result = [airing for airing in kept if selected(airing)][:count]
            cursor, position, reset = resume, start, not overrides_changed
            # Roll the cursor forward one local day at a time; never retain a year of forecast rows.
            while position < end and len(result) < count:
                day = calendar.start_of_day(position)
                following = calendar.adding_days(day, 1)
                chunk = engine.build(position, min(end, following), resume=cursor, reset_start=reset)
                result += [airing for airing in chunk if selected(airing)][:count - len(result)]
                if not chunk or chunk[-1].end <= position:
                    break
                cursor, position, reset = chunk[-1], chunk[-1].end, False
            return result

    def timeline(self, request: PreviewRequest) -> ScheduleTimeline:
        """Swift `timeline(_:)` (Channels/ScheduleTimeline.swift)."""
        from primetime.channels.schedule_timeline import timeline
        with self._lock:
            return timeline(self, request)

