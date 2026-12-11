"""Port of `App.swift` (partial): the services the routes share, the router and the server's startup.

TODO(wave 3): the provider (`JellyfinClient`), `CollectionPublisher`, `BatchEditor`, `LibrarySync`,
`PlayoutService`, `FanartClient`, the remaining route groups, the tuner socket, the background tasks and the
reload loop.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any, TypeVar

from primetime.configuration import ConfigurationError, JellyfinSource, ServerConfiguration
from primetime.database.sqlite import Database, SQLiteError
from primetime.operations.backup import Backups, ConfigLock, add_backup_routes
from primetime.operations.live_tv_adapter import LiveTVAdapter, add_live_tv_viewing_route
from primetime.operations.operations import Event, OperationLog, Outcome, add_system_routes
from primetime.providers.credential_store import CredentialStore
from primetime.util import local_timezone
from primetime.web import FileMiddleware, HTTPError, Request, Router, Server

T = TypeVar("T")


@dataclass
class HealthResponse:
    status: str
    milestone: str
    sqliteVersion: str
    schemaVersion: int
    jellyfinConfigured: bool


@dataclass
class AppServices:
    """Everything the routes need, built once per server generation (Swift `AppServices`)."""

    db: Database
    provider: Any = None
    log: OperationLog | None = None
    live_tv_adapter: LiveTVAdapter | None = None
    webhook_secret: str | None = None
    #: fanart.tv logo suggestions; None without FANART_API_KEY. TODO(wave 3): FanartClient.
    fanart: Any = None
    public_directory: str | None = None
    #: Credentials entered in the web admin (`credentials.json`); None where saving isn't supported.
    credentials: CredentialStore | None = None
    jellyfin_source: JellyfinSource = JellyfinSource.none
    #: Transport for the connect-Jellyfin flow; None uses the network. Tests inject a stub.
    setup_transport: Any = None
    #: Rebuilds the server from its current configuration (Swift `ReloadSignal`).
    reload: Callable[[], None] = field(default=lambda: None)
    reload_delay: float = 0.5
    #: Where uploaded logos and images live.
    config_directory: str = field(default_factory=tempfile.gettempdir)
    database_path: str = ":memory:"
    # TODO(wave 3): built from `db` and `provider` in Swift's initializer.
    publisher: Any = None
    batch_editor: Any = None
    sync: Any = None
    playout: Any = None

    def logo_path(self, file: str) -> str:
        return os.path.join(self.config_directory, "logos", file)

    def image_path(self, file: str) -> str:
        """Uploaded collection images, under `images/` in the config directory."""
        return os.path.join(self.config_directory, "images", file)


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

    router.get("health", health)
    # TODO(wave 3): router.get("jellyfin/ping", ...) with require_provider and upstream.
    api = router.group("api")
    add_backup_routes(api, services)
    # TODO(wave 3): add_setup_routes(api, services)
    add_live_tv_viewing_route(api, services)
    add_system_routes(api, services)
    # TODO(wave 3): library, channel, rule, batch, logo suggestion, collection and publication routes.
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


def seconds_until_next_nightly_run(now: datetime | None = None) -> float:
    """Seconds until the next local 3:00 AM (process `TZ`)."""
    zone = local_timezone()
    current = (now or datetime.now(zone)).astimezone(zone)
    candidate = current.replace(hour=3, minute=0, second=0, microsecond=0)
    if candidate <= current:
        candidate = (candidate.replace(tzinfo=None) + timedelta(days=1)).replace(tzinfo=zone)
    return max(1.0, candidate.timestamp() - current.timestamp())


# MARK: Startup


def main(argv: list[str] | None = None) -> int:
    """Swift `PrimeTimeServer.main()`. `python -m primetime` serves; `python -m primetime restore BACKUP.json`
    restores a backup while the server is stopped."""
    arguments = sys.argv if argv is None else argv
    try:
        return _main(arguments)
    except (ConfigurationError, SQLiteError, OSError) as error:
        # Configuration and SQLite messages never contain secrets.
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
        # TODO(wave 3): loop while run_generation asks to reload, rereading ServerConfiguration each time.
        run_generation(configuration, db, log, is_reload=False)
        return 0
    finally:
        config_lock.release()


def run_generation(configuration: ServerConfiguration, db: Database, log: OperationLog, is_reload: bool) -> bool:
    """Runs one generation of the server until the process is asked to stop. Returns True when asked to reload
    (wave 3), False on shutdown."""
    # TODO(wave 3): provider = JellyfinClient(configuration.jellyfin) when configured; PersonalDataCache.prepare.
    provider = None
    has_public = os.path.isdir(configuration.public_directory)
    stop = threading.Event()
    services = AppServices(
        db=db, provider=provider, log=log, webhook_secret=configuration.webhook_secret,
        public_directory=configuration.public_directory if has_public else None,
        config_directory=configuration.config_directory, database_path=configuration.database_path,
        live_tv_adapter=LiveTVAdapter(configuration.live_tv_adapter_url) if configuration.live_tv_adapter_url else None,
        credentials=CredentialStore(configuration.config_directory),
        jellyfin_source=configuration.jellyfin_source)
    # TODO(wave 3): services.fanart, services.reload (sets a reload event), and the background tasks: playout
    # catch-up and startup sync, the nightly 3:00 AM sync (seconds_until_next_nightly_run) and failed-sync recovery.
    # TODO(wave 3): serve make_tuner_router(services) on UnixServer(configuration.tuner_socket) alongside.
    server = Server(make_router(services), configuration.host, configuration.port)

    def request_stop(signum: int, frame: Any) -> None:
        stop.set()

    previous = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    server.start()
    try:
        stop.wait()
    finally:
        server.shutdown()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return False
