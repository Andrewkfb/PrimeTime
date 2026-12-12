"""Port of `Sync/PersonalDataCache.swift`.

The account whose Jellyfin user data is in SQLite. A new account becomes ready after a full catalog write, so missing
user data isn't mistaken for a negative rule match.
"""
from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from primetime.database.sqlite import Database

if TYPE_CHECKING:
    from primetime.configuration import JellyfinConfiguration

_KEY = "jellyfinPersonalDataScope"
_PENDING = "pending\n"


class PersonalDataCache:
    class State(StrEnum):
        none = "none"
        pending = "pending"
        ready = "ready"

    def __init__(self, db: Database):
        self.db = db

    def state(self) -> PersonalDataCache.State:
        saved = self._value()
        if saved is None:
            return PersonalDataCache.State.ready  # Database predates account tracking.
        if saved == "none":
            return PersonalDataCache.State.none
        return PersonalDataCache.State.pending if saved.startswith(_PENDING) else PersonalDataCache.State.ready

    def prepare(self, configuration: JellyfinConfiguration | None) -> None:
        def body() -> None:
            saved = self._value()
            user_id = configuration.personal_user_id if configuration is not None else None
            scope = None
            if user_id is not None and configuration is not None:
                scope = f"{configuration.base_url}\n{user_id.lower().replace('-', '')}"
            if scope is not None and (saved == "ready\n" + scope or saved == _PENDING + scope):
                return
            if scope is None and saved == "none":
                return
            # An inherited account on the first restart still owns the old cache.
            if saved is None and scope is not None and configuration is not None \
                    and configuration.inherits_personal_data:
                self._set("ready\n" + scope)
                return
            self.db.run("""
                UPDATE items SET favorite = 0, played = 0, position_ticks = 0, play_count = 0,
                    last_played = NULL, favorited_at = NULL
                WHERE favorite <> 0 OR played <> 0 OR position_ticks <> 0 OR play_count <> 0
                    OR last_played IS NOT NULL OR favorited_at IS NOT NULL
                """)
            self.db.run("UPDATE video_groups SET favorite = 0 WHERE provider_id IS NOT NULL AND favorite <> 0")
            self._set(_PENDING + scope if scope is not None else "none")

        self.db.transaction(body)

    def complete_full_sync(self) -> None:
        """Called in the same transaction as the successful catalog write."""
        saved = self._value()
        if saved is not None and saved.startswith(_PENDING):
            self._set("ready\n" + saved[len(_PENDING):])

    def _value(self) -> str | None:
        rows = self.db.query("SELECT value FROM settings WHERE key = ?", _KEY)
        return rows[0].string("value") if rows else None

    def _set(self, value: str) -> None:
        self.db.run("INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", _KEY, value)
