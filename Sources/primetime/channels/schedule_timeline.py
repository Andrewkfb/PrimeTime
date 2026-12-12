"""Port of `Channels/ScheduleTimeline.swift`: the admin-only, read-only forecast of one local day. No stream URLs,
credentials or cursor internals are returned."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from primetime.core.channels import date_from_seconds
from primetime.programming.channel_programming import ChannelProgramming

if TYPE_CHECKING:
    from primetime.channels.channel_routes import PreviewRequest
    from primetime.programming.playout_service import PlayoutService


@dataclass
class ScheduleTimelineBlock:
    """Swift `ScheduleTimeline.Block`."""

    start: datetime
    end: datetime
    title: str
    subtitle: str | None
    kind: str
    itemID: int
    mediaKind: str
    seriesTitle: str | None
    templateID: str | None
    slotID: str | None
    trimmed: bool
    loop: bool
    preserved: bool


@dataclass
class ScheduleTimelineSlot:
    """Swift `ScheduleTimeline.Slot`."""

    id: str
    templateID: str
    number: int
    plannedStart: datetime | None = None
    actualStart: datetime | None = None


@dataclass
class ScheduleTimeline:
    Block = ScheduleTimelineBlock
    Slot = ScheduleTimelineSlot

    date: str
    timeZone: str
    dayStart: datetime
    dayEnd: datetime
    coveredFrom: datetime
    coveredThrough: datetime
    truncated: bool
    historical: bool
    blocks: list[ScheduleTimelineBlock]
    slots: list[ScheduleTimelineSlot]


def timeline(service: PlayoutService, request: PreviewRequest) -> ScheduleTimeline:
    """Swift `PlayoutService.timeline(_:)`. Raises `ChannelValidationError`."""
    from primetime.channels.channel_store import ChannelValidationError
    from primetime.channels.guide_queries import GuideQueries

    calendar = service.calendar
    key = request.date
    if key:
        if not ChannelProgramming.valid_date(key):
            raise ChannelValidationError("Preview dates use YYYY-MM-DD.")
        # DateFormatter "yyyy-MM-dd" in the calendar's zone: local midnight, or the first instant after a
        # midnight DST gap; it must format back to the same text.
        year, month, day = (int(part) for part in key.split("-"))
        parsed = calendar.resolve(year, month, day)
        if ChannelProgramming.date_key(parsed, calendar) != key:
            raise ChannelValidationError("Preview dates use YYYY-MM-DD.")
        selected: float = parsed
    else:
        selected = service.now()
    start = calendar.start_of_day(selected)
    end = calendar.adding_days(start, 1)
    programming = copy.deepcopy(request.programming) if request.programming is not None else ChannelProgramming()
    programming.validate(request.entries, request.orderMode)
    # Fetch one extra so a dense day is explicitly marked incomplete rather than drawn as off air.
    limit = 2000
    today = calendar.start_of_day(service.now())
    preview = [airing for airing in service.preview(
        request.id, request.orderMode, request.entries,
        follow=request.followCollectionOrder if request.followCollectionOrder is not None else True,
        programming=programming, date=None if start == today and request.id is None else start, count=limit + 1)
        if float(airing.start) < float(end) and float(airing.end) > float(start)]
    drafts = preview[:limit]
    airings = GuideQueries(service.db).preview_airings(drafts, request.id if request.id is not None else 0)
    blocks = [ScheduleTimelineBlock(
        start=airing.start, end=airing.end, title=airing.title, subtitle=airing.subtitle, kind=draft.airing_kind,
        itemID=airing.itemID, mediaKind=airing.kind, seriesTitle=airing.seriesTitle,
        templateID=draft.source_template_id, slotID=draft.source_slot_id,
        trimmed=draft.out_point is not None and not draft.loop, loop=draft.loop,
        preserved=draft.preserved_in_preview) for draft, airing in zip(drafts, airings)]
    template = (programming.template(start, calendar) if programming.mode == ChannelProgramming.Mode.programmed
                else None)
    slots: list[ScheduleTimelineSlot] = []
    if template is not None:
        for index, slot in enumerate(template.slots):
            planned = None
            if not programming.shuffleSlots and slot.startMinute is not None:
                planned = date_from_seconds(calendar.setting_time(start, slot.startMinute // 60,
                                                                  slot.startMinute % 60, 0))
            first = next((draft for draft in drafts
                          if draft.source_template_id == template.id and draft.source_slot_id == slot.id), None)
            slots.append(ScheduleTimelineSlot(id=slot.id, templateID=template.id, number=index + 1,
                                              plannedStart=planned,
                                              actualStart=date_from_seconds(first.start) if first else None))
    first_start = drafts[0].start if drafts else end
    last_end = drafts[-1].end if drafts else first_start
    return ScheduleTimeline(
        date=ChannelProgramming.date_key(start, calendar), timeZone=calendar.identifier,
        dayStart=date_from_seconds(start), dayEnd=date_from_seconds(end),
        coveredFrom=date_from_seconds(max(start, first_start)), coveredThrough=date_from_seconds(min(end, last_end)),
        truncated=len(preview) > limit, historical=start < calendar.start_of_day(service.now()),
        blocks=blocks, slots=slots)


def add_schedule_timeline_route(api: Any, services: Any) -> None:
    """Swift `addScheduleTimelineRoute(_:services:)`."""
    from primetime.channels.channel_routes import PreviewRequest, channel_error

    def post_timeline(request: Any) -> ScheduleTimeline:
        body = request.decode(PreviewRequest)
        try:
            return services.playout.timeline(body)
        except Exception as error:  # noqa: BLE001 - channelError maps validation errors and rethrows the rest
            raise channel_error(error) from None

    api.post("channels/timeline", post_timeline)
