"""Port of `App.swift`: the services the routes share, the router, the nightly schedule and the server's startup.

The process holds the config lock, database and operation log for its whole life. Everything else is rebuilt in each
"generation" (`Generation`) when Jellyfin credentials change, without exiting: the routes, background threads, the
public HTTP server and the tuner's Unix-socket server stop, and a new generation binds the same port and socket.
SIGTERM and SIGINT end the current generation and the process.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from http import HTTPStatus
from typing import Any, TypeVar

from primetime.channels.channel_routes import add_channel_routes
from primetime.channels.fanart import FanartClient, add_logo_suggestion_routes
from primetime.collections.collection_publishing import CollectionPublisher, add_publication_routes
from primetime.collections.collection_routes import add_collection_routes
from primetime.configuration import ConfigurationError, JellyfinSource, ServerConfiguration
from primetime.core.library import MediaLibrary
from primetime.database.sqlite import Database, SQLiteError
from primetime.library.batch_edit import add_batch_routes
from primetime.library.batch_undo import BatchEditor
from primetime.library.library_routes import add_library_routes
from primetime.operations.backup import Backups, ConfigLock, add_backup_routes
from primetime.operations.live_tv_adapter import LiveTVAdapter, add_live_tv_viewing_route
from primetime.operations.operations import Event, OperationLog, Outcome, add_system_routes
from primetime.operations.setup_routes import ReloadSignal, add_setup_routes
from primetime.operations.tuner_routes import SourceOpener, make_tuner_router
from primetime.programming.playout_service import PlayoutService
from primetime.providers.credential_store import CredentialStore
from primetime.providers.jellyfin_client import JellyfinClient
from primetime.providers.tuner_media_transport import TunerMediaTransport
from primetime.rules.rule_routes import add_rule_routes
from primetime.sync.library_sync import LibrarySync
from primetime.sync.personal_data_cache import PersonalDataCache
from primetime.util import iso_now, local_timezone
from primetime.web import FileMiddleware, HTTPError, Request, Router, Server, UnixServer

T = TypeVar("T")

#: Seconds a process shutdown waits for background work before exiting anyway (`docker stop` waits 10).
SHUTDOWN_GRACE = 8.0


@dataclass
class HealthResponse:
    status: str
    milestone: str
    sqliteVersion: str
    schemaVersion: int
    jellyfinConfigured: bool


@dataclass
class PingResponse:
    libraries: list[MediaLibrary]


@dataclass
class AppServices:
    """Everything the routes need, built once per server generation (Swift `AppServices`).

    As in Swift's initializer, `publisher`, `batch_editor`, `playout` and `sync` are built from `db` and `provider`
    unless given; the sync refreshes the playout after user-data changes, and the playout and published collections
    after a full or incremental sync, ignoring their failures (Swift `try?`)."""

    db: Database
    provider: Any = None
    publisher: CollectionPublisher | None = None
    batch_editor: BatchEditor | None = None
    log: OperationLog | None = None
    sync: LibrarySync | None = None
    playout: PlayoutService | None = None
    live_tv_adapter: LiveTVAdapter | None = None
    webhook_secret: str | None = None
    #: fanart.tv logo suggestions; None without FANART_API_KEY.
    fanart: FanartClient | None = None
    public_directory: str | None = None
    #: Credentials entered in the web admin (`credentials.json`); None where saving isn't supported.
    credentials: CredentialStore | None = None
    jellyfin_source: JellyfinSource = JellyfinSource.none
    #: Transport for the connect-Jellyfin flow; None uses the network. Tests inject a stub.
    setup_transport: Any = None
    #: Rebuilds the server from its current configuration (see `ReloadSignal`).
    reload: Callable[[], None] = field(default=lambda: None)
    #: Seconds between answering a setup change and reloading.
    reload_delay: float = 0.5
    #: Where uploaded logos and images live.
    config_directory: str = field(default_factory=tempfile.gettempdir)
    database_path: str = ":memory:"

    def __post_init__(self) -> None:
        if self.publisher is None:
            self.publisher = CollectionPublisher(self.db, self.provider)
        if self.batch_editor is None:
            self.batch_editor = BatchEditor(self.db)
        if self.playout is None:
            self.playout = PlayoutService(self.db)
        if self.sync is None:
            playout, publisher = self.playout, self.publisher

            def after_user_data() -> None:
                _quietly(playout.refresh_all)

            def after_sync() -> None:
                # A sync can add, remove or fix items; rebuild only the channels whose program list changed.
                _quietly(playout.refresh_all)
                _quietly(publisher.refresh_all)

            self.sync = LibrarySync(self.db, self.provider, log=self.log, after_user_data=after_user_data,
                                    after_sync=after_sync)

    def logo_path(self, file: str) -> str:
        return os.path.join(self.config_directory, "logos", file)

    def image_path(self, file: str) -> str:
        """Uploaded collection images, under `images/` in the config directory."""
        return os.path.join(self.config_directory, "images", file)


def _quietly(action: Callable[[], Any]) -> None:
    """Swift `try?` around a call whose result is unused."""
    try:
        action()
    except Exception:  # noqa: BLE001
        pass


def make_router(services: AppServices) -> Router:
    """Swift `makeRouter(services:)`."""
    router = Router()
    if services.public_directory is not None:
        router.add_middleware(FileMiddleware(services.public_directory, cache_control=[("text/*", "no-cache")],
                                             search_for_index_html=True))
    provider = services.provider

    def health(_: Request) -> HealthResponse:
        return HealthResponse(status="ok", milestone="Phase 1", sqliteVersion=sqlite3.sqlite_version,
                              schemaVersion=services.db.schema_version, jellyfinConfigured=provider is not None)

    def ping(_: Request) -> PingResponse:
        connected = require_provider(provider)
        return PingResponse(libraries=[library.media_library for library in upstream(connected.libraries)])

    router.get("health", health)
    router.get("jellyfin/ping", ping)
    add_backup_routes(router.group("api"), services)
    add_setup_routes(router.group("api"), services)
    add_live_tv_viewing_route(router.group("api"), services)
    add_system_routes(router.group("api"), services)
    add_library_routes(router.group("api"), services)
    add_channel_routes(router.group("api"), services)
    add_rule_routes(router.group("api"), services)
    add_batch_routes(router.group("api"), services)
    add_logo_suggestion_routes(router.group("api"), services)
    add_collection_routes(router.group("api"), services)
    add_publication_routes(router.group("api"), services)
    return router


def require_provider(provider: Any) -> Any:
    if provider is None:
        raise HTTPError(HTTPStatus.SERVICE_UNAVAILABLE, "Jellyfin is not connected. Open Channels or Library to connect "
                        "Jellyfin (or set JELLYFIN_URL and JELLYFIN_API_KEY on the container).")
    return provider


def upstream(body: Callable[[], T]) -> T:
    """Runs `body` against the provider, hiding upstream details: errors may contain credentials, URLs or media
    paths."""
    try:
        return body()
    except HTTPError:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPError(HTTPStatus.BAD_GATEWAY,
                        "Jellyfin connection failed. Check its address, API key and availability.") from None


def seconds_until_next_nightly_run(now: float | datetime | None = None, zone: Any = None) -> float:
    """Seconds until the next local 3:00 AM (process `TZ`, or `zone`).

    Swift `Calendar.nextDate(after:matching: 3:00:00, matchingPolicy: .nextTime)`: the first 3:00 strictly after
    `now`. Where a daylight-saving gap skips 3:00, `.nextTime` takes the first moment after the gap, which is what a
    `zoneinfo` time in the gap resolves to with `fold=0`. Where 3:00 happens twice, the first one is used."""
    zone = zone or local_timezone()
    if now is None:
        moment = time.time()
    elif isinstance(now, datetime):
        moment = now.timestamp()
    else:
        moment = float(now)
    day: date = datetime.fromtimestamp(moment, zone).date()
    for offset in range(3):
        candidate = datetime.combine(day + timedelta(days=offset), clock_time(3), tzinfo=zone).timestamp()
        if candidate > moment:
            return max(1.0, candidate - moment)
    return 86_400.0


# MARK: Generations


class Generation:
    """One generation of the server (Swift `runGeneration`): its services, background threads, public HTTP server and
    tuner Unix-socket server. `start()` binds both servers and starts the background work; `wait()` blocks until a
    reload is requested (True) or `stop_requested()` turns true (False); `stop()` releases the port and socket and
    waits for every thread it started."""

    def __init__(self, configuration: ServerConfiguration, db: Database, log: OperationLog, is_reload: bool,
                 open: SourceOpener | None = None):  # noqa: A002 - Swift label
        self.configuration = configuration
        self.db = db
        self.log = log
        self.is_reload = is_reload
        self.open: SourceOpener = open or TunerMediaTransport.open
        self.reload_signal = ReloadSignal()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.server: Server | None = None
        self.tuner_server: UnixServer | None = None
        self._stopped = False

        provider = JellyfinClient(configuration.jellyfin) if configuration.jellyfin is not None else None
        self.personal_data = PersonalDataCache(db)
        self.personal_data.prepare(configuration.jellyfin)
        self.waiting_for_personal_data = self.personal_data.state() is PersonalDataCache.State.pending
        has_public = os.path.isdir(configuration.public_directory)
        services = AppServices(db=db, provider=provider, log=log, webhook_secret=configuration.webhook_secret,
                               public_directory=configuration.public_directory if has_public else None,
                               config_directory=configuration.config_directory,
                               database_path=configuration.database_path)
        services.fanart = FanartClient(configuration.fanart_key) if configuration.fanart_key is not None else None
        services.live_tv_adapter = (LiveTVAdapter(configuration.live_tv_adapter_url)
                                    if configuration.live_tv_adapter_url is not None else None)
        services.credentials = CredentialStore(configuration.config_directory)
        services.jellyfin_source = configuration.jellyfin_source
        services.reload = self.reload_signal.fire
        self.services = services

    # Lifecycle

    def start(self) -> Generation:
        try:
            self.server = Server(make_router(self.services), self.configuration.host, self.configuration.port)
            self.tuner_server = UnixServer(make_tuner_router(self.services, open=self.open),
                                           self.configuration.tuner_socket)
        except BaseException:
            self.stop()
            raise
        # Catch the playout up at startup, then sync daily at 3:00 AM local time (TZ) and extend every channel's
        # 7-day playout. A startup sync also runs if the last one is over a day old, and after a reload (new
        # credentials mean a different server or personal-data account).
        self._spawn(self._startup_and_nightly, "primetime-nightly")
        self._spawn(self._recover_failed_syncs, "primetime-sync-recovery")
        self.server.start()
        self.tuner_server.start()
        return self

    def wait(self, stop_requested: Callable[[], bool] = lambda: False, poll: float = 0.2) -> bool:
        """Blocks until a reload is requested (True) or `stop_requested()` returns True or `cancel()` is called
        (False). Polls `stop_requested` so a signal handler only needs to set a flag."""
        while True:
            if stop_requested():
                return False
            if self.reload_signal.wait(timeout=poll):
                return True
            if self._stop.is_set():
                return False

    def cancel(self) -> None:
        """Ends `wait()` without a reload."""
        self._stop.set()
        self.reload_signal.cancel()

    def stop(self, timeout: float | None = None) -> bool:
        """Stops listening (graceful: requests in progress get up to 5 seconds), stops the background work and the
        sync, and waits for this generation's threads. Returns False if `timeout` seconds passed first.

        A reload waits without a limit, so two generations never sync at once. On process shutdown the caller passes
        a limit. SWIFT-PARITY: Swift's cancellation also aborts in-flight Jellyfin requests; urllib requests can't be
        interrupted, so a sync blocked on Jellyfin would otherwise hold `docker stop` until the request times out
        (up to a minute for a library page). The remaining daemon threads end with the process."""
        deadline = None if timeout is None else time.monotonic() + timeout
        if not self._stopped:
            self._stopped = True
            self._stop.set()
            self.reload_signal.cancel()
            # Requests in progress (a tuner stream, say) get up to 5 seconds, or half the limit.
            grace = 5.0 if timeout is None else min(5.0, timeout / 2)
            for server in (self.server, self.tuner_server):
                if server is not None:
                    server.shutdown(grace)
            self._spawn(self.services.sync.shutdown, "primetime-sync-shutdown")
        for thread in self._threads:
            thread.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    @property
    def threads(self) -> list[threading.Thread]:
        return list(self._threads)

    # Background work

    def _spawn(self, target: Callable[[], None], name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _startup_and_nightly(self) -> None:
        services, sync = self.services, self.services.sync
        if not self.waiting_for_personal_data:
            _quietly(services.playout.refresh_all)
        status = sync.status
        refresh_media_formats = sync.requires_media_format_refresh()
        stale = status.lastSuccessAt is None or time.time() - status.lastSuccessAt.timestamp() > 86_400
        if (self.is_reload or self.waiting_for_personal_data or status.waitingForScan or refresh_media_formats
                or stale):
            sync.start_full("reconnect" if self.is_reload else "startup")
        while not self._stop.is_set():
            if self._stop.wait(seconds_until_next_nightly_run()):
                break
            sync.run_full("schedule")
            self.log.record(Event.nightly, Outcome.started)
            try:
                # A successful full sync already refreshed playout through after_sync. Keep extending the last
                # usable cache when the provider is absent or unavailable.
                current = sync.status
                try:
                    pending = self.personal_data.state() is PersonalDataCache.State.pending
                except Exception:  # noqa: BLE001 - Swift `try?`: an unreadable state is not "pending"
                    pending = False
                if services.provider is None or ((current.state == "failed" or current.waitingForScan)
                                                 and not pending):
                    services.playout.refresh_all()
                self.db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('lastNightly', ?)", iso_now())
                self.log.record(Event.nightly, Outcome.succeeded)
            except Exception:  # noqa: BLE001
                self.log.record(Event.nightly, Outcome.failed)

    def _recover_failed_syncs(self) -> None:
        sync = self.services.sync
        while not self._stop.is_set():
            status = sync.status
            if (status.state == "failed" and status.finishedAt is not None
                    and time.time() - status.finishedAt.timestamp() >= 60):
                sync.start_full("recovery")
            if self._stop.wait(60):
                break


def run_generation(configuration: ServerConfiguration, db: Database, log: OperationLog, is_reload: bool,
                   stop_requested: Callable[[], bool] = lambda: False) -> bool:
    """Swift `runGeneration`: runs one generation of the server. Returns True when asked to reload (the port is
    released and the background work has stopped), False when the process is shutting down."""
    generation = Generation(configuration, db, log, is_reload).start()
    reloading = False
    try:
        reloading = generation.wait(stop_requested)
        return reloading
    finally:
        generation.stop(timeout=None if reloading else SHUTDOWN_GRACE)


# MARK: Startup


class _StopFlag:
    """Set from a signal handler. Only a plain attribute is touched there: a handler that took a lock the
    interrupted main thread already held would deadlock."""

    def __init__(self) -> None:
        self.requested = False

    def __call__(self) -> bool:
        return self.requested


def main(argv: list[str] | None = None) -> int:
    """Swift `PrimeTimeServer.main()`. `python -m primetime` serves; `python -m primetime restore BACKUP.json`
    restores a backup while the server is stopped."""
    arguments = sys.argv if argv is None else argv
    try:
        return _main(arguments)
    except (ConfigurationError, SQLiteError, OSError) as error:
        # Configuration and SQLite messages never contain secrets; OS errors carry no URL or key.
        print(f"PrimeTime: {error}", file=sys.stderr)
        return 1


def _main(arguments: list[str]) -> int:
    configuration = ServerConfiguration(load_saved_credentials=True)
    os.makedirs(configuration.config_directory, exist_ok=True)
    config_lock = ConfigLock(configuration.config_directory)
    try:
        Backups.recover_interrupted_restore(configuration.config_directory)
        if len(arguments) > 1:
            if len(arguments) != 3 or arguments[1] != "restore":
                raise ConfigurationError("Usage: PrimeTimeServer restore BACKUP.json (server must be stopped)")
            if os.stat(arguments[2]).st_size > Backups.max_bytes * 2:
                raise ConfigurationError("Backup archive is too large.")
            with open(arguments[2], "rb") as handle:
                previous = Backups.restore(handle.read(), configuration.config_directory)
            print(f"Restore complete. Previous state retained at {previous}")
            return 0
        # The lock, database and log live for the whole process. Everything else is rebuilt in each "generation"
        # when Jellyfin credentials change, without exiting (a container may have no restart policy).
        db = Database(configuration.database_path)
        db.migrate()
        log = OperationLog(configuration.config_directory)
        log.record(Event.startup, Outcome.started)
        stop = _StopFlag()
        previous_handlers = _install_signal_handlers(stop)
        try:
            is_reload = False
            while run_generation(configuration, db, log, is_reload, stop):
                is_reload = True
                configuration = ServerConfiguration(load_saved_credentials=True)
        finally:
            for sig, handler in previous_handlers.items():
                signal.signal(sig, handler)
        return 0
    finally:
        config_lock.release()


def _install_signal_handlers(stop: _StopFlag) -> dict[int, Any]:
    """SIGTERM (`docker stop`) and SIGINT end the process gracefully, as Hummingbird's service lifecycle does."""
    if threading.current_thread() is not threading.main_thread():
        return {}

    def request_stop(signum: int, frame: Any) -> None:
        stop.requested = True

    return {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
