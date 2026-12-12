"""Port of `Sync/LibrarySync.swift`: mirrors the provider's library into the SQLite cache.

Swift's `actor LibrarySync` becomes a class whose state is guarded by a lock. Runs are serialized like the actor's
task chain: each queued run gets its own daemon thread that waits for the previous run to finish, so a full sync, a
webhook batch or a recheck never overlap. The debounce and scan-retry tasks are cancellable timer threads.
"""
from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.database.sqlite import Database
from primetime.providers.jellyfin_client import JellyfinError, URLError, is_timeout
from primetime.providers.library_provider import ProviderLibrary
from primetime.sync.faststart_probe import FaststartProbe
from primetime.sync.library_writer import LibraryWriter, PackedItem
from primetime.sync.personal_data_cache import PersonalDataCache
from primetime.util import iso8601_datetime, release_memory

if TYPE_CHECKING:
    from primetime.operations.operations import OperationLog
    from primetime.providers.library_provider import LibraryProvider

STEPS = ["Connecting", "Reading libraries", "Reading collections", "Saving", "Checking files"]


@dataclass
class SyncSummary:
    movies: int = 0
    series: int = 0
    episodes: int = 0
    videos: int = 0
    videoGroups: int = 0
    collections: int = 0
    relinked: int = 0
    missing: int = 0
    flagged: int = 0
    slow: int = 0
    probed: int = 0
    probeFailures: int = 0


@dataclass(kw_only=True)
class SyncStatus:
    state: str = "idle"  # idle, running, failed
    waitingForScan: bool = False
    trigger: str | None = None
    step: str | None = None
    stepIndex: int = 0
    stepCount: int = len(STEPS)
    detail: str | None = None
    startedAt: datetime | None = None
    finishedAt: datetime | None = None
    lastSuccessAt: datetime | None = None
    error: str | None = None
    summary: SyncSummary | None = None


class CancellationError(Exception):
    """Swift `CancellationError`: the run was cancelled because the server is shutting down."""


class SyncStepError(Exception):
    """Names the step a sync failed in and why, without the raw error text: provider and transport errors can carry
    URLs, tokens or paths."""

    def __init__(self, context: str, underlying: BaseException):
        super().__init__(context)
        self.context = context
        self.underlying = underlying

    @staticmethod
    def describe(error: BaseException) -> str:
        if isinstance(error, SyncStepError):
            return f"{error.context} failed: {SyncStepError._reason(error.underlying)}"
        if isinstance(error, JellyfinError):
            return error.description
        return f"Sync failed: {SyncStepError._reason(error)}"

    @staticmethod
    def _reason(error: BaseException) -> str:
        if isinstance(error, JellyfinError):
            return error.description
        if is_timeout(error):
            return "Jellyfin took too long to respond."
        if isinstance(error, URLError):
            if error.code in (URLError.cannot_connect_to_host, URLError.cannot_find_host,
                              URLError.network_connection_lost, URLError.not_connected_to_internet):
                return "PrimeTime lost its connection to Jellyfin."
            return f"network error {error.code}."
        if isinstance(error, swiftjson.DecodeError):
            # Coding keys and indexes only, never values.
            path: list[str | int] = list(error.path)
            if error.kind == "keyNotFound" and error.key is not None:
                path.append(error.key)
            keys = "".join(f"[{part}]" if isinstance(part, int) else "." + str(part) for part in path)
            keys = "".join(ch for ch in keys if ch.isalpha() or ch.isnumeric() or ch in "[]._")
            return "Jellyfin sent an item PrimeTime couldn't read" + ("." if not keys else f" (at {keys[:120]}).")
        if isinstance(error, CancellationError):
            return "it was cancelled."
        return f"{type(error).__name__}."


class _Job:
    __slots__ = ("done", "cancelled")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.cancelled = False


class _Delayed:
    """A cancellable `Task { try await Task.sleep(for:); ... }`."""

    def __init__(self, delay: float, action: Callable[[_Delayed], None]):
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(delay, action), daemon=True,
                                        name="library-sync-timer")
        self._thread.start()

    def _run(self, delay: float, action: Callable[[_Delayed], None]) -> None:
        if self._cancel.wait(max(0.0, delay)):
            return
        action(self)

    @property
    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        self._cancel.set()


_FORMAT_KEY = "tunerMediaEligibility"
_job_context = threading.local()


class LibrarySync:
    """Swift `actor LibrarySync`. Delays are in seconds."""

    steps = STEPS
    probe_concurrency = 4

    def __init__(self, db: Database, provider: LibraryProvider | None, log: OperationLog | None = None,
                 scan_retry_delay: float = 60.0, after_user_data: Callable[[], None] | None = None,
                 after_sync: Callable[[], None] | None = None):
        self.log = log
        self.db = db
        self.provider = provider
        self._lock = threading.RLock()
        self._status = SyncStatus()
        self._queue: _Job | None = None
        self._full_sync_queued = False
        self._scan_retry: _Delayed | None = None
        self._recheck_after_scan = False
        self._shutting_down = False
        self._pending_user_data: set[str] = set()
        self._user_debounce: _Delayed | None = None
        self._pending_changed: set[str] = set()
        self._pending_removed: set[str] = set()
        self._debounce: _Delayed | None = None
        self._run_counter = 0
        self._scan_retry_delay = scan_retry_delay
        self._after_user_data = after_user_data
        self._after_sync = after_sync
        try:
            rows = db.query("SELECT finished_at FROM sync_runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1")
            finished = rows[0].string("finished_at") if rows else None
            if finished is not None:
                self._status.lastSuccessAt = _parse_iso8601(finished)
        except Exception:  # noqa: BLE001 - Swift `try?`
            pass
        if provider is not None:
            try:
                rows = db.query("SELECT status FROM sync_runs WHERE trigger <> 'webhook' ORDER BY id DESC LIMIT 1")
                latest = rows[0].string("status") if rows else None
            except Exception:  # noqa: BLE001
                latest = None
            self._status.waitingForScan = latest == "deferred"

    @property
    def status(self) -> SyncStatus:
        """A snapshot of the current status."""
        with self._lock:
            return dataclasses.replace(self._status)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._status.state == "running"

    def requires_media_format_refresh(self) -> bool:
        try:
            rows = self.db.query("SELECT value FROM settings WHERE key = ?", _FORMAT_KEY)
            stored = rows[0].string("value") if rows else None
        except Exception:  # noqa: BLE001
            stored = None
        return stored != "true"

    def shutdown(self) -> None:
        """Stops queued and running work (the server is being rebuilt with different credentials) and waits.

        SWIFT-PARITY: cancelling the Swift task also aborts its in-flight URLSession requests; urllib requests can't
        be interrupted, so the run stops at its next cancellation check, after the current request returns or times
        out."""
        with self._lock:
            self._shutting_down = True
            for timer in (self._scan_retry, self._user_debounce, self._debounce):
                if timer is not None:
                    timer.cancel()
            self._scan_retry = self._user_debounce = self._debounce = None
            running = self._queue
            if running is not None:
                running.cancelled = True
        if running is not None:
            running.done.wait()

    def start_full(self, trigger: str, recheck: bool = False) -> bool:
        """Starts a full sync in the background. Returns False if one is already running or queued."""
        with self._lock:
            if self.provider is None or self._shutting_down or self._status.state == "running" \
                    or self._full_sync_queued:
                return False
            self._full_sync_queued = True
            self._enqueue(lambda: self._perform_full(trigger, recheck))
            return True

    def run_full(self, trigger: str, recheck: bool = False) -> None:
        """Runs a full sync and waits for it (scheduler and tests)."""
        with self._lock:
            if self.provider is None or self._shutting_down:
                return
            self._full_sync_queued = True
            self._enqueue(lambda: self._perform_full(trigger, recheck))
        self._wait_for_queue()

    def enqueue_changes(self, changed: list[str], removed: list[str], delay: float | None = None,
                        user_data_only: bool = False) -> None:
        """Webhook entry point: collects item IDs and syncs them after a quiet period, so a library scan's burst of
        events becomes one batch."""
        with self._lock:
            if user_data_only and not removed:
                self._pending_user_data.update(changed)
                # A fixed window also makes progress during continuous playback events.
                if self._user_debounce is None:
                    self._user_debounce = _Delayed(60.0 if delay is None else delay,
                                                   lambda timer: self._flush_user_data())
                return
            self._pending_changed.update(changed)
            self._pending_removed.update(removed)
            self._pending_changed -= self._pending_removed
            if self._debounce is not None:
                self._debounce.cancel()
            self._debounce = _Delayed(5.0 if delay is None else delay, lambda timer: self.flush_changes())

    def flush_changes(self) -> None:
        with self._lock:
            changed, removed = list(self._pending_changed), list(self._pending_removed)
            self._pending_changed = set()
            self._pending_removed = set()
            self._pending_user_data -= set(changed)
            self._pending_user_data -= set(removed)
            if self.provider is not None and not (not changed and not removed):
                self._enqueue(lambda: self._perform_incremental(changed, removed))
        # Wait even with nothing pending: the debounce may have started this batch already.
        self._flush_user_data()
        self._wait_for_queue()

    def _flush_user_data(self) -> None:
        with self._lock:
            if self._user_debounce is not None:
                self._user_debounce.cancel()
            self._user_debounce = None
            ids = list(self._pending_user_data - self._pending_changed - self._pending_removed)
            self._pending_user_data = set()
            if self.provider is not None and ids:
                self._enqueue(lambda: self._perform_user_data(ids))
        self._wait_for_queue()

    def _perform_user_data(self, ids: list[str]) -> None:
        provider = self.provider
        if provider is None:
            return
        try:
            if PersonalDataCache(self.db).state() is not PersonalDataCache.State.ready:
                return
        except Exception:  # noqa: BLE001 - Swift `try?`
            return
        stamp, run_id = self._begin("webhook")
        try:
            items = provider.user_data(ids)
            writer = LibraryWriter(self.db, stamp)
            self.db.transaction(lambda: writer.write_user_data(items))
            self._finish(run_id, writer.counts(writer.summary), None)
            if self._after_user_data is not None:
                self._after_user_data()
        except Exception as error:  # noqa: BLE001
            self._finish(run_id, None, error)

    def _enqueue(self, work: Callable[[], None]) -> None:
        """Chains `work` after the last queued run (call with the lock held)."""
        previous = self._queue
        job = _Job()
        self._queue = job

        def run() -> None:
            if previous is not None:
                previous.done.wait()
            _job_context.job = job
            try:
                work()
            except Exception:  # noqa: BLE001 - a run never takes the chain down
                pass
            finally:
                _job_context.job = None
                release_memory()
                job.done.set()

        threading.Thread(target=run, daemon=True, name="library-sync").start()

    def _wait_for_queue(self) -> None:
        with self._lock:
            job = self._queue
        if job is None:
            return
        if getattr(_job_context, "job", None) is job:
            return  # Called from the run itself (Swift awaits a task that is already running it).
        job.done.wait()

    @staticmethod
    def _check_cancellation() -> None:
        job = getattr(_job_context, "job", None)
        if job is not None and job.cancelled:
            raise CancellationError

    # MARK: Runs

    def _begin(self, trigger: str) -> tuple[str, int]:
        from primetime.operations.operations import Event, Outcome
        if self.log is not None:
            self.log.record(Event.webhook if trigger == "webhook" else Event.sync, Outcome.started)
        with self._lock:
            self._run_counter += 1
            counter = self._run_counter
            started = datetime.now(timezone.utc)
            self._status = SyncStatus(state="running", waitingForScan=self._status.waitingForScan, trigger=trigger,
                                      step=STEPS[0], stepIndex=0, startedAt=started,
                                      lastSuccessAt=self._status.lastSuccessAt)
        iso = iso8601_datetime(started)
        try:
            run_id = self.db.insert("INSERT INTO sync_runs (trigger, started_at, status) VALUES (?, ?, 'running')",
                                    trigger, iso)
        except Exception:  # noqa: BLE001 - Swift `try?`
            run_id = 0
        return f"{iso}#{counter}", run_id

    def _step(self, index: int, detail: str | None = None) -> None:
        with self._lock:
            self._status.stepIndex = index
            self._status.step = STEPS[index]
            self._status.detail = detail

    def _set_detail(self, detail: str | None) -> None:
        with self._lock:
            self._status.detail = detail

    def _finish(self, run_id: int, summary: SyncSummary | None, error: BaseException | None,
                deferred: bool = False) -> None:
        from primetime.operations.operations import Event, Outcome
        with self._lock:
            trigger = self._status.trigger
        if self.log is not None:
            outcome = Outcome.deferred if deferred else (Outcome.succeeded if error is None else Outcome.failed)
            self.log.record(Event.webhook if trigger == "webhook" else Event.sync, outcome)
        finished = datetime.now(timezone.utc)
        with self._lock:
            status = self._status
            status.finishedAt = finished
            status.summary = summary
            status.detail = None
            if error is not None:
                status.state = "failed"
                status.error = SyncStepError.describe(error)
            else:
                status.state = "idle"
                status.step = None
                if not deferred:
                    status.lastSuccessAt = finished
            message = status.error
        summary_json = None
        if summary is not None:
            try:
                summary_json = swiftjson.encode(summary)
            except (TypeError, ValueError):
                summary_json = None
        try:
            self.db.run("UPDATE sync_runs SET finished_at = ?, status = ?, error = ?, summary = ? WHERE id = ?",
                        iso8601_datetime(finished), "deferred" if deferred else ("ok" if error is None else "failed"),
                        message, summary_json, run_id)
        except Exception:  # noqa: BLE001 - Swift `try?`
            pass

    def _perform_full(self, trigger: str, recheck: bool) -> None:
        provider = self.provider
        with self._lock:
            self._full_sync_queued = False
            if provider is None or self._shutting_down:
                return
            if self._scan_retry is not None:
                self._scan_retry.cancel()
            self._scan_retry = None
            recheck = recheck or self._recheck_after_scan
            self._recheck_after_scan = False
            self._status.waitingForScan = False
        stamp, run_id = self._begin(trigger)
        db = self.db
        try:
            initial_scan = provider.library_scan()
            self._check_cancellation()
            if initial_scan is not None and initial_scan.active:
                self._defer_full(run_id, trigger, recheck)
                return
            libraries = [library for library in provider.libraries() if LibraryWriter.is_supported(library)]
            self._step(1)
            fetched: list[tuple[ProviderLibrary, list[PackedItem]]] = []
            for library in libraries:
                self._set_detail(library.name)
                try:
                    # PERFORMANCE: packed as each page arrives (see `PackedItem`); Swift keeps `[ProviderItem]`.
                    fetched.append((library, [PackedItem(item) for item in provider.iter_items_in(library)]))
                except Exception as error:  # noqa: BLE001
                    raise SyncStepError(f"Reading “{library.name}”", error) from None
            self._step(2)
            collections = provider.collections()
            final_scan = provider.library_scan()
            self._check_cancellation()
            if final_scan is not None and (final_scan.active or (
                    initial_scan is not None and final_scan.last_finished_at != initial_scan.last_finished_at)):
                self._defer_full(run_id, trigger, recheck)
                return
            self._step(3)
            writer = LibraryWriter(db, stamp)

            def save() -> SyncSummary:
                if recheck:
                    db.run("UPDATE items SET faststart = NULL, faststart_size = NULL WHERE faststart = 0")
                writer.write_full(fetched, collections)
                PersonalDataCache(db).complete_full_sync()
                db.run("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", _FORMAT_KEY, "true")
                return dataclasses.replace(writer.summary)

            summary = db.transaction(save)
            # PERFORMANCE: Swift keeps the fetched library until the run returns. Dropping it here means the probe
            # and the playout refresh in `after_sync` (which builds its own rule index) don't hold both at once.
            fetched.clear()
            collections = []
            writer.release_lookups()
            self._refresh_video_folders(provider, libraries)
            self._step(4)
            self._probe(provider, writer, summary)
            summary = writer.counts(summary)
            self._finish(run_id, summary, None)
            if self._after_sync is not None:
                self._after_sync()
        except Exception as error:  # noqa: BLE001
            self._finish(run_id, None, error)

    def _defer_full(self, run_id: int, trigger: str, recheck: bool) -> None:
        with self._lock:
            self._status.waitingForScan = True
        self._finish(run_id, None, None, deferred=True)
        with self._lock:
            if self._shutting_down:
                return
            self._recheck_after_scan = recheck
            self._scan_retry = _Delayed(self._scan_retry_delay, lambda timer: self._retry_after_scan(trigger, timer))

    def _retry_after_scan(self, trigger: str, timer: _Delayed) -> None:
        with self._lock:
            if timer.is_cancelled or self._shutting_down or self._full_sync_queued:
                return
            self._full_sync_queued = True
            self._enqueue(lambda: self._perform_full(trigger, False))

    def _perform_incremental(self, changed: list[str], removed: list[str]) -> None:
        provider = self.provider
        if provider is None:
            return
        stamp, run_id = self._begin("webhook")
        db = self.db
        try:
            self._step(1, f"{len(changed)} changed, {len(removed)} removed")
            items = [] if not changed else provider.items(changed)
            self._step(2)
            collections = provider.collections()
            self._step(3)
            writer = LibraryWriter(db, stamp)
            complete = db.transaction(lambda: writer.write_incremental(items, removed, collections))
            if not complete:
                # An episode arrived before its series was cached: fall back to a full sync.
                self._finish(run_id, dataclasses.replace(writer.summary), None)
                self._perform_full("webhook", False)
                return
            cached_libraries = writer.cached_libraries()
            touched_library_ids = set()
            for item in items:
                if item.path is None:
                    continue
                found = LibraryWriter.library(item.path, cached_libraries)
                if found is not None:
                    touched_library_ids.add(found[0].id)
            libraries = [library for library, _ in cached_libraries if library.id in touched_library_ids]
            self._refresh_video_folders(provider, libraries)
            self._step(4)
            summary = dataclasses.replace(writer.summary)
            self._probe(provider, writer, summary)
            summary = writer.counts(summary)
            self._finish(run_id, summary, None)
            if PersonalDataCache(db).state() is not PersonalDataCache.State.pending and self._after_sync is not None:
                self._after_sync()
        except Exception as error:  # noqa: BLE001
            self._finish(run_id, None, error)

    def _refresh_video_folders(self, provider: LibraryProvider, libraries: list[ProviderLibrary]) -> None:
        db = self.db
        for library in libraries:
            if not library.is_video_library:
                continue
            folders = provider.video_folders(library)

            def save(folders: Any = folders) -> None:
                for folder in folders:
                    path = folder.path[:-1] if folder.path.endswith("/") else folder.path
                    db.run("UPDATE video_groups SET provider_id = ?, favorite = ? WHERE path = ? AND missing = 0",
                           folder.id, folder.favorite, path)

            db.transaction(save)

    def _probe(self, provider: LibraryProvider, writer: LibraryWriter, summary: SyncSummary) -> None:
        """Probes candidates in small batches to keep the NAS and Jellyfin responsive; updates `summary`."""
        candidates = writer.probe_candidates()
        done = 0

        def probe(candidate: LibraryWriter.ProbeCandidate) -> tuple[int, FaststartProbe.Result | None]:
            try:
                return candidate.id, FaststartProbe.probe(candidate.provider_id, provider)
            except Exception:  # noqa: BLE001 - Swift `try?`
                return candidate.id, None

        with ThreadPoolExecutor(max_workers=self.probe_concurrency, thread_name_prefix="faststart-probe") as pool:
            for start in range(0, len(candidates), self.probe_concurrency):
                batch = candidates[start:start + self.probe_concurrency]
                for item_id, result in pool.map(probe, batch):
                    done += 1
                    if result is not None and result.faststart is not None:
                        writer.record_probe(item_id, result)
                        summary.probed += 1
                    else:
                        summary.probeFailures += 1
                self._set_detail(f"{done} of {len(candidates)}")


def _parse_iso8601(text: str) -> datetime | None:
    """`ISO8601DateFormatter().date(from:)` for the whole-second UTC form PrimeTime writes."""
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
