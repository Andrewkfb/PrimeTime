"""Port of `Channels/Fanart.swift`: fanart.tv logos for a channel's movies and shows (optional; needs FANART_API_KEY).
fanart.tv has no network-logo endpoint, so suggestions come from what the channel plays: each show's and movie's clear
logo. The API key is only ever placed in the request URL; it is never logged or returned."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from primetime.providers.jellyfin_client import HTTPResult, Transport, network_transport
from primetime.util import swift_int


@dataclass
class FanartLogo:
    """Swift `FanartClient.Logo`."""

    url: str
    #: The movie or show it belongs to.
    source: str
    language: str | None = None
    likes: int = 0


class FanartClient:
    Logo = FanartLogo

    def __init__(self, api_key: str, transport: Transport | None = None):
        self.api_key = api_key
        # Swift: an ephemeral URLSession with an 8 second request timeout.
        self.transport: Transport = transport or network_transport(request_timeout=8, resource_timeout=7 * 86_400)

    def __repr__(self) -> str:  # Never show the key.
        return "FanartClient()"

    def logos(self, movie_tmdb: str | None, show_tvdb: str | None, title: str) -> list[FanartLogo]:
        """Movie logos by TMDB ID (`hdmovielogo`, then `movielogo`), show logos by TVDB ID (`hdtvlogo`, then
        `clearlogo`). Any failure yields no logos."""
        if show_tvdb is not None:
            path, keys = f"tv/{show_tvdb}", ["hdtvlogo", "clearlogo"]
        elif movie_tmdb is not None:
            path, keys = f"movies/{movie_tmdb}", ["hdmovielogo", "movielogo"]
        else:
            return []
        url = ("https://webservice.fanart.tv/v3/" + urllib.parse.quote(path, safe="/:@!$&'()*+,;=-._~")
               + "?api_key=" + urllib.parse.quote(self.api_key, safe="!$'()*,;:@/?-._~"))
        try:
            result: HTTPResult = self.transport(urllib.request.Request(url))
        except Exception:  # noqa: BLE001 - `try?` in Swift
            return []
        if result.status != 200:
            return []
        try:
            payload = json.loads(result.data)
        except (ValueError, UnicodeDecodeError):
            return []
        if not isinstance(payload, dict):
            return []
        logos: list[FanartLogo] = []
        for key in keys:
            images = _images(payload.get(key))
            if images is None:
                continue
            for image in images:
                if image["url"].startswith("https://"):
                    likes = swift_int(image["likes"] or "")
                    logos.append(FanartLogo(url=image["url"], source=title, language=image["lang"],
                                            likes=likes if likes is not None else 0))
        # English and language-neutral logos first, most liked first; two per title is plenty.
        ranked = sorted(logos, key=lambda logo: (logo.language not in ("en", "00", None), -logo.likes))
        return ranked[:2]


def _images(value: Any) -> list[dict[str, Any]] | None:
    """Swift `[Image].self` decoding: every element needs a string `url`; `lang` and `likes` are optional strings.
    Any mismatch drops the whole list."""
    if not isinstance(value, list):
        return None
    result = []
    for element in value:
        if not isinstance(element, dict) or not isinstance(element.get("url"), str):
            return None
        lang, likes = element.get("lang"), element.get("likes")
        if (lang is not None and not isinstance(lang, str)) or (likes is not None and not isinstance(likes, str)):
            return None
        result.append({"url": element["url"], "lang": lang, "likes": likes})
    return result


@dataclass
class LogoSuggestions:
    configured: bool
    logos: list[FanartLogo]


def add_logo_suggestion_routes(api: Any, services: Any) -> None:
    """Swift `addLogoSuggestionRoutes(_:services:)`."""
    from primetime.channels.channel_store import ChannelStore
    from primetime.programming.program_list import ProgramList

    db = services.db

    # Up to eight of the channel's movies and shows, in content order.
    def suggestions(request: Any) -> LogoSuggestions:
        id = request.params.require_int("id")  # noqa: A001 - Swift name
        fanart = services.fanart
        if fanart is None:
            return LogoSuggestions(configured=False, logos=[])
        entries = ChannelStore(db).entries(id)
        programs = ProgramList.expand(entries, db, follow_collection_order=False)
        titles: list[tuple[str, str | None, str | None]] = []
        seen: set[int] = set()
        for program in programs:
            if len(titles) >= 8:
                break
            rows = db.query("""
                SELECT i.kind, i.title, i.provider_ids, i.series_id, s.title AS s_title, s.provider_ids AS s_ids FROM items i
                LEFT JOIN items s ON s.id = i.series_id WHERE i.id = ?
                """, program.item_id)
            if not rows:
                continue
            row = rows[0]
            series_id = row.int("series_id")
            key = series_id if series_id is not None else program.item_id
            if row.string("kind") == "video" or key in seen:
                continue
            seen.add(key)
            is_episode = row.string("kind") == "episode"
            ids = _string_dictionary(row.string("s_ids") if is_episode else row.string("provider_ids"))
            name = (row.string("s_title") if is_episode else row.string("title")) or ""
            titles.append((name, None if is_episode else ids.get("Tmdb"), ids.get("Tvdb") if is_episode else None))
        logos: list[FanartLogo] = []
        for name, tmdb, tvdb in titles:
            logos += fanart.logos(tmdb, tvdb, name)
        return LogoSuggestions(configured=True, logos=logos)

    api.get("channels/:id/logo-suggestions", suggestions)


def _string_dictionary(text: str | None) -> dict[str, str]:
    """Swift `try? JSONDecoder().decode([String: String].self, ...)`, empty on any mismatch."""
    if text is None:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        return {}
    return value
