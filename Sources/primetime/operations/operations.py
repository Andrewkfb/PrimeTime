"""Port of `Operations/Operations.swift`: the operation log and the system status and log routes."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.util import iso_now
from primetime.web import Response

if TYPE_CHECKING:
    from primetime.web import Request, RouterGroup


class Event(StrEnum):
    """Swift `OperationLog.Event`."""

    sync = "sync"
    webhook = "webhook"
    nightly = "nightly"
    startup = "startup"
    batch = "batch"


class Outcome(StrEnum):
    """Swift `OperationLog.Outcome`."""

    started = "started"
    succeeded = "succeeded"
    failed = "failed"
    deferred = "deferred"


@dataclass
class Entry:
    """Swift `OperationLog.Entry`: one JSON line."""

    time: str
    event: str
    outcome: str
    id: int | None = None


class OperationLog:
    """Only fixed event names, outcomes and numeric identifiers enter the persistent log (`logs/operations.jsonl`,
    rotated at `max_bytes` into `operations.1.jsonl` … `operations.<generations>.jsonl`)."""

    Event = Event
    Outcome = Outcome
    Entry = Entry

    def __init__(self, directory: str, max_bytes: int = 1_048_576, generations: int = 5):
        self._lock = threading.Lock()
        self.directory = os.path.join(directory, "logs")
        self.max_bytes = max_bytes
        self.generations = generations
        self.failed = False

    def record(self, event: Event, outcome: Outcome, id: int | None = None) -> None:  # noqa: A002 - Swift name
        with self._lock:
            try:
                os.makedirs(self.directory, exist_ok=True)
                file = self._file(0)
                try:
                    size = os.stat(file).st_size
                except OSError:
                    size = 0
                if size >= self.max_bytes:
                    oldest = self._file(self.generations)
                    if os.path.exists(oldest):
                        os.remove(oldest)
                    for n in range(self.generations - 1, -1, -1):
                        source = self._file(n)
                        if os.path.exists(source):
                            os.rename(source, self._file(n + 1))
                line = swiftjson.encode_bytes(Entry(time=iso_now(), event=Event(event).value,
                                                    outcome=Outcome(outcome).value, id=id)) + b"\n"
                with open(file, "ab") as handle:
                    handle.write(line)
                self.failed = False
            except OSError:
                self.failed = True

    @property
    def is_writable(self) -> bool:
        with self._lock:
            return not self.failed

    def _file(self, generation: int) -> str:
        name = "operations.jsonl" if generation == 0 else f"operations.{generation}.jsonl"
        return os.path.join(self.directory, name)

    def _files(self) -> list[str]:
        """The active file first, then each rotated generation: newest file to oldest."""
        return [self._file(0)] + [self._file(n) for n in range(1, max(self.generations, 1) + 1)]

    def recent(self, limit: int) -> list[Entry]:
        """The most recent entries, newest first. Unreadable lines are skipped."""
        with self._lock:
            entries: list[Entry] = []
            for file in self._files():
                if len(entries) >= limit:
                    break
                try:
                    with open(file, "rb") as handle:
                        data = handle.read()
                except OSError:
                    continue
                for line in reversed([part for part in data.split(b"\n") if part]):
                    try:
                        entries.append(swiftjson.decode(Entry, swiftjson.loads(line)))
                    except swiftjson.DecodeError:
                        continue
                    if len(entries) == limit:
                        break
            return entries

    def export(self) -> bytes:
        """Every retained generation joined oldest to newest, as JSON Lines."""
        with self._lock:
            parts: list[bytes] = []
            for file in reversed(self._files()):
                try:
                    with open(file, "rb") as handle:
                        part = handle.read()
                except OSError:
                    continue
                if not part:
                    continue
                parts.append(part if part.endswith(b"\n") else part + b"\n")
            return b"".join(parts)


@dataclass
class OperationLogLine:
    """Swift `OperationLogPage.Line`."""

    time: str
    event: str
    outcome: str
    id: int | None = None
    subject: str | None = None


@dataclass
class OperationLogPage:
    available: bool
    entries: list[OperationLogLine]


@dataclass
class SystemStatusRun:
    """Swift `SystemStatus.Run`."""

    startedAt: str | None = None
    finishedAt: str | None = None
    status: str | None = None


@dataclass
class SystemStatusHorizon:
    """Swift `SystemStatus.Horizon`."""

    id: int
    name: str
    seconds: int
    warning: bool


@dataclass
class SystemStatus:
    fullSync: SystemStatusRun | None
    webhookSync: SystemStatusRun | None
    nightly: str | None
    channels: list[SystemStatusHorizon]
    jellyfinConfigured: bool
    jellyfinVersion: str | None
    logging: str


def jellyfin_client(provider: Any) -> Any:
    """Swift `services.provider as? JellyfinClient`. Until the Jellyfin client is ported this is duck-typed: a
    provider with a `server_version()` method counts as a Jellyfin client.
    TODO(wave 3): use `isinstance(provider, JellyfinClient)` once it exists."""
    if provider is not None and callable(getattr(provider, "server_version", None)):
        return provider
    return None


def add_system_routes(api: RouterGroup, services: Any) -> None:
    """Swift `addSystemRoutes`: `system/status`, `system/logs` and `system/logs/download`.
    Uses `services.db`, `services.provider` and `services.log`."""

    def status(_: Request) -> SystemStatus:
        db = services.db

        def run(condition: str) -> SystemStatusRun | None:
            rows = db.query(f"SELECT started_at, finished_at, status FROM sync_runs WHERE {condition} "
                            "ORDER BY id DESC LIMIT 1")
            if not rows:
                return None
            row = rows[0]
            return SystemStatusRun(startedAt=row.string("started_at"), finishedAt=row.string("finished_at"),
                                   status=row.string("status"))

        now = int(time.time())
        horizons = []
        for row in db.query("SELECT c.id, c.name, MAX(a.end) AS end FROM channels c "
                            "LEFT JOIN airings a ON a.channel_id = c.id GROUP BY c.id ORDER BY c.number"):
            end = row.int("end")
            seconds = max(0, (now if end is None else end) - now)
            horizons.append(SystemStatusHorizon(id=row.int("id"), name=row.string("name"), seconds=seconds,
                                                warning=seconds < 2 * 86400))
        jellyfin = jellyfin_client(services.provider)
        full_sync = run("trigger != 'webhook'")
        webhook_sync = run("trigger = 'webhook'")
        nightly_rows = db.query("SELECT value FROM settings WHERE key = 'lastNightly'")
        version = None
        if jellyfin is not None:
            try:
                version = jellyfin.server_version()
            except Exception:  # noqa: BLE001 - Swift `try?`
                version = None
        log = services.log
        return SystemStatus(fullSync=full_sync, webhookSync=webhook_sync,
                            nightly=nightly_rows[0].string("value") if nightly_rows else None,
                            channels=horizons, jellyfinConfigured=jellyfin is not None, jellyfinVersion=version,
                            logging="ok" if log is not None and log.is_writable else "unavailable")

    # Entries hold only fixed event/outcome names and numeric IDs; names are looked up here for display.
    def logs(request: Request) -> OperationLogPage:
        log = services.log
        if log is None:
            return OperationLogPage(available=False, entries=[])
        requested = request.query.get_int("limit")
        limit = min(max(200 if requested is None else requested, 1), 1000)
        entries = log.recent(limit)

        def names(table: str, column: str, ids: list[int]) -> dict[int, str]:
            if not ids:
                return {}
            placeholders = ",".join("?" for _ in ids)
            rows = services.db.query(f"SELECT id, {column} AS name FROM {table} WHERE id IN ({placeholders})", *ids)
            result: dict[int, str] = {}
            for row in rows:
                row_id, name = row.int("id"), row.string("name")
                if row_id is not None and name is not None and row_id not in result:
                    result[row_id] = name
            return result

        # Resolve subjects for retained log entries from earlier releases.
        channels = names("channels", "name", list({e.id for e in entries if e.event == "live" and e.id is not None}))
        items = names("items", "title", list({e.id for e in entries if e.event == "playback" and e.id is not None}))

        def subject(entry: Entry) -> str | None:
            if entry.id is None:
                return None
            if entry.event == "live":
                return channels.get(entry.id)
            if entry.event == "playback":
                return items.get(entry.id)
            return None

        return OperationLogPage(available=True, entries=[
            OperationLogLine(time=e.time, event=e.event, outcome=e.outcome, id=e.id, subject=subject(e))
            for e in entries])

    def download(_: Request) -> Response:
        data = services.log.export() if services.log is not None else b""
        return Response(200, [("Content-Type", "application/x-ndjson"),
                              ("Content-Disposition", 'attachment; filename="primetime-operations.jsonl"'),
                              ("Cache-Control", "no-store")], data)

    api.get("system/status", status)
    api.get("system/logs", logs)
    api.get("system/logs/download", download)
