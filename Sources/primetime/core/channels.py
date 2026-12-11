"""Port of `PrimeTimeCore/Channels.swift`: response models for the public channel and guide endpoints.

Swift `Date` fields are aware UTC `datetime`s, which `swiftjson` encodes as ISO 8601 like Hummingbird does.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum

from primetime.swiftjson import json_field


class OrderMode(StrEnum):
    #: Entries in the order you arrange them; each entry plays in its natural order.
    custom = "custom"
    #: Everything shuffled, reshuffled each local day.
    random = "random"
    #: Oldest release first.
    releaseDate = "releaseDate"
    #: All of one show before cycling to the next.
    show = "show"
    #: One season of a show, then a season of the next show.
    season = "season"
    #: Episodes by season and episode number, interleaving shows.
    seasonEpisode = "seasonEpisode"
    #: Blocks of three episodes per show, taking turns.
    miniMarathon = "miniMarathon"


def date_from_seconds(seconds: float) -> datetime:
    """Swift `Date(timeIntervalSince1970:)` as an aware UTC datetime."""
    return datetime.fromtimestamp(seconds, timezone.utc)


def seconds(date: datetime) -> float:
    """Swift `date.timeIntervalSince1970`."""
    return date.timestamp()


@dataclass
class ChannelSummary:
    id: int
    number: int
    name: str
    #: An uploaded or linked logo, or a generated one.
    logoURL: str
    favorite: bool
    groupIDs: list[int]
    orderMode: OrderMode
    entryCount: int


@dataclass
class ChannelGroupInfo:
    id: int
    name: str
    channelCount: int


@dataclass
class ChannelList:
    """`GET /api/channels`: every channel by number, plus the channel groups."""

    channels: list[ChannelSummary]
    groups: list[ChannelGroupInfo]


@dataclass
class FavoriteRequest:
    """`PUT /api/channels/{id}/favorite`."""

    favorite: bool


@dataclass
class Airing:
    id: int
    channelID: int
    start: datetime
    end: datetime
    itemID: int
    #: movie, episode or video
    kind: str
    title: str
    #: Episode code and title, or the series or group name.
    subtitle: str | None = None
    seriesTitle: str | None = None
    seasonNumber: int | None = None
    episodeNumber: int | None = None
    year: int | None = None
    officialRating: str | None = None
    overview: str | None = None
    #: Artwork through PrimeTime (relative to the server).
    imageURL: str | None = None
    #: program, filler, fallback or offAir.
    airingKind: str | None = None
    #: Seconds within the source file. None inPoint is zero; None outPoint is the natural end.
    inPoint: float | None = None
    outPoint: float | None = None
    loop: bool | None = None
    guideGroup: str | None = None
    guideTitle: str | None = None
    guideHidden: bool | None = None


@dataclass
class GuideChannel:
    channel: ChannelSummary
    airings: list[Airing]


@dataclass
class GuideResponse:
    #: Swift `from` (a Python keyword); encoded and decoded as "from".
    from_: datetime = json_field("from")
    to: datetime
    #: Channels matching the filter, before the channel window was applied.
    totalChannels: int
    channels: list[GuideChannel]
    timeZone: str | None = None


@dataclass
class NowResponse:
    channel: ChannelSummary
    current: Airing | None
    next: Airing | None
