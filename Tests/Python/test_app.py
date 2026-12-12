"""App-level tests for the port of `App.swift`: every Swift route is registered, generations bind and release the public
port and the tuner socket, background work runs and stops, and the process exits cleanly on SIGTERM/SIGINT and
reloads in place. Synthetic data only; every server listens on loopback or a temporary socket."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock

from primetime import app
from primetime.app import AppServices, Generation, make_router
from primetime.configuration import ServerConfiguration
from primetime.database.sqlite import Database
from primetime.operations.operations import OperationLog
from primetime.operations.tuner_routes import make_tuner_router
from primetime.providers.credential_store import CredentialStore, SavedCredentials
from primetime.providers.jellyfin_client import JellyfinClient
from support import scratch, test_database
from test_setup_jellyfin import FakeJellyfin

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Every route the Swift server registers (`grep` of `api.`/`router.` registrations in `Sources/PrimeTimeServer` at `46dfa93`), with
#: its group prefix. The public router serves all but the `/v1/` routes, which only the tuner router serves.
SWIFT_ROUTES = {
    ("GET", "/health"), ("GET", "/jellyfin/ping"),
    ("DELETE", "/api/channel-groups/:id"), ("DELETE", "/api/channels/:id"), ("DELETE", "/api/channels/:id/logo"),
    ("DELETE", "/api/collections/:id"), ("DELETE", "/api/collections/:id/image"), ("DELETE", "/api/setup/jellyfin"),
    ("GET", "/api/channel-groups"), ("GET", "/api/channels"), ("GET", "/api/channels/:id"),
    ("GET", "/api/channels/:id/logo"), ("GET", "/api/channels/:id/logo-suggestions"), ("GET", "/api/channels/:id/upnext"),
    ("GET", "/api/channels/lineup"), ("GET", "/api/channels/next-number"), ("GET", "/api/collections"),
    ("GET", "/api/collections/:id"), ("GET", "/api/collections/:id/image"), ("GET", "/api/collections/:id/publication"),
    ("GET", "/api/guide"), ("GET", "/api/guide.xml"), ("GET", "/api/images/items/:id"),
    ("GET", "/api/jellyfin-collections/:id"), ("GET", "/api/library"), ("GET", "/api/library/batches"),
    ("GET", "/api/library/filler-clips"), ("GET", "/api/library/filler-folders"), ("GET", "/api/library/groups/:id"),
    ("GET", "/api/library/items"), ("GET", "/api/library/items/:id"), ("GET", "/api/library/search"),
    ("GET", "/api/library/sync"), ("GET", "/api/library/test"), ("GET", "/api/now"), ("GET", "/api/playout"),
    ("GET", "/api/rules/fields"), ("GET", "/api/rules/suggestions"), ("GET", "/api/setup/jellyfin"),
    ("GET", "/api/setup/jellyfin-live-tv"), ("GET", "/api/setup/jellyfin/users"), ("GET", "/api/system/backup"),
    ("GET", "/api/system/logs"), ("GET", "/api/system/logs/download"), ("GET", "/api/system/status"),
    ("POST", "/api/channel-groups"), ("POST", "/api/channels"), ("POST", "/api/channels/:id/duplicate"),
    ("POST", "/api/channels/preview"), ("POST", "/api/channels/renumber"), ("POST", "/api/channels/timeline"),
    ("POST", "/api/collections"), ("POST", "/api/collections/:id/channel"), ("POST", "/api/collections/:id/duplicate"),
    ("POST", "/api/collections/from-jellyfin"), ("POST", "/api/collections/from-jellyfin/:id"),
    ("POST", "/api/collections/preview"), ("POST", "/api/hooks/jellyfin"), ("POST", "/api/library/batch"),
    ("POST", "/api/library/batches/:id/revert"), ("POST", "/api/library/recheck"), ("POST", "/api/library/sync"),
    ("POST", "/api/rules/preview"), ("POST", "/api/setup/jellyfin"),
    ("PUT", "/api/channel-groups/:id"), ("PUT", "/api/channels/:id"), ("PUT", "/api/channels/:id/favorite"),
    ("PUT", "/api/channels/:id/logo"), ("PUT", "/api/collections/:id"), ("PUT", "/api/collections/:id/image"),
    ("PUT", "/api/collections/:id/publication"), ("PUT", "/api/setup/jellyfin/personal-account"),
}
SWIFT_TUNER_ROUTES = {
    ("GET", "/v1/channels/:id/airings/:airing/source"), ("HEAD", "/v1/channels/:id/airings/:airing/source"),
    ("GET", "/v1/channels/:id/now"), ("GET", "/v1/source-status"),
}


def registered(router) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()

    def walk(node, path: list[str]) -> None:
        if node.handlers:
            found.update((method, "/" + "/".join(path)) for method in node.handlers)
        for name, child in node.literals.items():
            walk(child, path + [name])
        for name, child in node.captures:
            walk(child, path + [":" + name])

    walk(router._root, [])
    return found


class RouterTests(unittest.TestCase):
    def test_the_routers_register_every_swift_route(self):
        self.assertEqual(len(SWIFT_ROUTES) + len(SWIFT_TUNER_ROUTES), 76)
        services = AppServices(db=test_database())
        self.assertEqual(registered(make_router(services)), SWIFT_ROUTES)
        self.assertEqual(registered(make_tuner_router(services)), SWIFT_TUNER_ROUTES)

    def test_services_are_built_like_swift(self):
        services = AppServices(db=test_database(), config_directory="/config")
        self.assertIsNotNone(services.publisher)
        self.assertIsNotNone(services.batch_editor)
        self.assertIsNotNone(services.playout)
        self.assertIsNotNone(services.sync)
        self.assertIs(services.publisher.db, services.db)
        self.assertEqual(services.logo_path("1.png"), "/config/logos/1.png")
        self.assertEqual(services.image_path("2.png"), "/config/images/2.png")

    def test_sync_callbacks_refresh_playout_and_publications_and_ignore_their_failures(self):
        calls: list[str] = []

        class Playout:
            def refresh_all(self):
                calls.append("playout")
                raise RuntimeError("playout failed")

        services = AppServices(db=test_database(), playout=Playout())  # type: ignore[arg-type]
        services.publisher.refresh_all = lambda: calls.append("publisher")  # type: ignore[method-assign]
        # Captured at construction, as in Swift.
        services.sync._after_sync()
        services.sync._after_user_data()
        self.assertEqual(calls, ["playout", "publisher", "playout"])


# MARK: Generations


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def short_socket_path(case: unittest.TestCase) -> str:
    # Unix socket paths are limited to 104 bytes; the default temporary directory on macOS is long.
    folder = tempfile.mkdtemp(prefix="pt-", dir="/tmp")
    case.addCleanup(shutil.rmtree, folder, True)
    return os.path.join(folder, "source.sock")


def unix_get(path: str, resource: str) -> tuple[int, bytes]:
    class Connection(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(5)
            self.sock.connect(path)

    connection = Connection("localhost", timeout=5)
    try:
        connection.request("GET", resource)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def get(port: int, resource: str, method: str = "GET", headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{resource}", method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def wait_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.root = scratch(self)
        self.port = free_port()
        self.socket = short_socket_path(self)
        self.environment = {"PRIMETIME_CONFIG_DIR": self.root, "PRIMETIME_PORT": str(self.port),
                            "PRIMETIME_TUNER_SOCKET": self.socket, "PRIMETIME_PUBLIC_DIR": os.path.join(ROOT, "Public")}
        self.db = Database(os.path.join(self.root, "primetime.sqlite"))
        self.db.migrate()
        self.log = OperationLog(self.root)

    def configuration(self, **extra: str) -> ServerConfiguration:
        return ServerConfiguration(environment={**self.environment, **extra}, load_saved_credentials=True)

    def start(self, is_reload: bool = False, **extra: str) -> Generation:
        generation = Generation(self.configuration(**extra), self.db, self.log, is_reload).start()
        self.addCleanup(generation.stop)
        return generation

    def test_a_generation_serves_both_routers_and_a_reload_rebinds_the_same_port(self):
        before = set(threading.enumerate())
        first = self.start()
        self.assertEqual(get(self.port, "/health")[0], 200)
        self.assertEqual(get(self.port, "/")[0], 200)  # Public/index.html
        self.assertEqual(get(self.port, "/v1/source-status")[0], 404)  # the tuner routes stay private
        self.assertEqual(stat.S_IMODE(os.lstat(self.socket).st_mode), 0o660)
        self.assertTrue(stat.S_ISSOCK(os.lstat(self.socket).st_mode))
        self.assertEqual(unix_get(self.socket, "/v1/source-status"), (200, b'{"sourceAccess":"unchecked"}'))
        self.assertEqual(unix_get(self.socket, "/v1/channels/1/now")[0], 404)
        self.assertEqual(unix_get(self.socket, "/health")[0], 404)  # and the public routes stay public

        first.services.reload()
        self.assertTrue(first.wait())
        self.assertTrue(first.stop(timeout=10))
        self.assertFalse(os.path.exists(self.socket))
        self.assertTrue(wait_until(lambda: set(threading.enumerate()) <= before),
                        [thread.name for thread in set(threading.enumerate()) - before])
        with self.assertRaises(OSError):
            get(self.port, "/health")

        second = self.start(is_reload=True)
        self.assertEqual(get(self.port, "/health")[0], 200)
        self.assertEqual(unix_get(self.socket, "/v1/source-status")[0], 200)
        second.cancel()
        self.assertFalse(second.wait())
        second.stop()
        self.assertTrue(wait_until(lambda: set(threading.enumerate()) <= before))

    def test_shutdown_stops_every_thread(self):
        before = set(threading.enumerate())
        jellyfin = FakeJellyfin()
        CredentialStore(self.root).save(SavedCredentials(url="http://nas:8096", api_key="old-key"))
        with mock.patch.object(app, "JellyfinClient", lambda configuration: JellyfinClient(configuration,
                                                                                         jellyfin.transport)):
            generation = self.start()
        self.assertTrue(wait_until(lambda: generation.services.sync.status.lastSuccessAt is not None))
        # Connections in progress, webhook timers and the sync queue all end with the generation.
        generation.services.sync.enqueue_changes(changed=["movie"], removed=[], delay=30)
        generation.services.sync.enqueue_changes(changed=["movie"], removed=[], delay=30, user_data_only=True)
        idle = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        idle.request("GET", "/health")
        idle.getresponse().read()
        self.assertTrue(generation.stop(timeout=10))
        idle.close()
        self.assertTrue(all(not thread.is_alive() for thread in generation.threads))
        self.assertTrue(wait_until(lambda: set(threading.enumerate()) <= before),
                        [thread.name for thread in set(threading.enumerate()) - before])

    def test_startup_syncs_when_reloading_or_stale_and_otherwise_only_refreshes_playout(self):
        jellyfin = FakeJellyfin()
        CredentialStore(self.root).save(SavedCredentials(url="http://nas:8096", api_key="old-key"))

        def triggers() -> list[str]:
            return [row.string("trigger") for row in self.db.query("SELECT trigger FROM sync_runs ORDER BY id")]

        with mock.patch.object(app, "JellyfinClient", lambda configuration: JellyfinClient(configuration,
                                                                                         jellyfin.transport)):
            first = self.start()
            self.assertTrue(wait_until(lambda: first.services.sync.status.lastSuccessAt is not None))
            first.stop()
            self.assertEqual(triggers(), ["startup"])  # the first sync ever
            quiet = self.start()
            time.sleep(0.3)
            quiet.stop()
            self.assertEqual(triggers(), ["startup"])  # recent, complete and nothing pending: no sync
            reloaded = self.start(is_reload=True)
            self.assertTrue(wait_until(lambda: triggers() == ["startup", "reconnect"]
                                       and not reloaded.services.sync.is_running))
            reloaded.stop()
            self.db.run("UPDATE sync_runs SET finished_at = '2000-01-01T00:00:00Z'")
            stale = self.start()
            self.assertTrue(wait_until(lambda: triggers()[-1:] == ["startup"] and len(triggers()) == 3))
            stale.stop()

    def test_nightly_runs_sync_extend_playout_and_record_the_run(self):
        waits = iter([0.05])
        with mock.patch.object(app, "seconds_until_next_nightly_run", lambda: next(waits, 3600)):
            generation = self.start()
            self.assertTrue(wait_until(lambda: self.db.query("SELECT value FROM settings WHERE key = 'lastNightly'")))
            generation.stop()
        with open(os.path.join(self.root, "logs", "operations.jsonl"), encoding="utf-8") as handle:
            events = [(entry["event"], entry["outcome"]) for entry in map(json.loads, handle)]
        self.assertEqual(events, [("nightly", "started"), ("nightly", "succeeded")])

    def test_a_failed_sync_is_retried_after_a_minute(self):
        jellyfin = FakeJellyfin()
        CredentialStore(self.root).save(SavedCredentials(url="http://nas:8096", api_key="old-key"))
        # Recent success and current media formats, so the startup task doesn't sync.
        self.db.run("INSERT INTO sync_runs (trigger, started_at, finished_at, status) VALUES ('startup', ?, ?, 'ok')",
                    *([datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")] * 2))
        self.db.run("INSERT OR REPLACE INTO settings (key, value) VALUES ('tunerMediaEligibility', 'true')")
        with mock.patch.object(app, "JellyfinClient", lambda configuration: JellyfinClient(configuration,
                                                                                         jellyfin.transport)):
            generation = Generation(self.configuration(), self.db, self.log, False)
        self.addCleanup(generation.stop)
        generation.services.sync._status.state = "failed"
        generation.services.sync._status.finishedAt = datetime.now(timezone.utc) - timedelta(seconds=61)
        generation.start()
        self.assertTrue(wait_until(lambda: self.db.query("SELECT id FROM sync_runs WHERE trigger = 'recovery'")))

    def test_a_port_in_use_releases_everything(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", self.port))
            busy.listen()
            before = set(threading.enumerate())
            with self.assertRaises(OSError):
                Generation(self.configuration(), self.db, self.log, False).start()
        self.assertTrue(set(threading.enumerate()) <= before)
        self.assertFalse(os.path.exists(self.socket))


# MARK: The process


class ProcessTests(unittest.TestCase):
    """`python -m primetime` as `docker run` starts it."""

    def launch(self, root: str, extra: dict[str, str] | None = None) -> tuple[subprocess.Popen, int]:
        port = free_port()
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("JELLYFIN_", "PRIMETIME_", "FANART_"))}
        environment.update(PYTHONPATH=os.path.join(ROOT, "Sources"), PRIMETIME_CONFIG_DIR=root,
                           PRIMETIME_PORT=str(port), PRIMETIME_TUNER_SOCKET=short_socket_path(self),
                           **(extra or {}))
        process = subprocess.Popen([sys.executable, "-m", "primetime"], env=environment, cwd=root,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self._kill, process)
        self.assertTrue(wait_until(lambda: self._healthy(port) or process.poll() is not None, 10))
        self.assertIsNone(process.poll(), process.stderr.read() if process.poll() is not None else "")
        return process, port

    @staticmethod
    def _healthy(port: int) -> bool:
        try:
            return get(port, "/health")[0] == 200
        except OSError:
            return False

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
        process.wait()
        for stream in (process.stdout, process.stderr):
            stream.close()

    def test_sigterm_and_sigint_stop_the_server_promptly(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            process, port = self.launch(scratch(self))
            started = time.monotonic()
            process.send_signal(sig)
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertLess(time.monotonic() - started, 5)
            self.assertEqual(process.stderr.read(), b"")
            with self.assertRaises(OSError):
                get(port, "/health")

    def test_forgetting_saved_credentials_reloads_in_place(self):
        root = scratch(self)
        # Saved credentials for a Jellyfin that refuses connections: the startup sync fails without leaving loopback.
        CredentialStore(root).save(SavedCredentials(url=f"http://127.0.0.1:{free_port()}", api_key="fixture-key"))
        process, port = self.launch(root)
        status = json.loads(get(port, "/api/setup/jellyfin")[1])
        self.assertEqual((status["source"], status["apiKeySaved"]), ("saved", True))
        self.assertEqual(get(port, "/api/setup/jellyfin", "DELETE", {"X-PrimeTime-Setup": "1"})[0], 200)
        self.assertTrue(wait_until(lambda: self._source(port) == "none", 10))
        self.assertIsNone(process.poll())
        self.assertEqual(json.loads(get(port, "/health")[1])["jellyfinConfigured"], False)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertNotIn(b"fixture-key", process.stdout.read() + process.stderr.read())
        with open(os.path.join(root, "logs", "operations.jsonl"), encoding="utf-8") as handle:
            self.assertEqual([json.loads(line)["event"] for line in handle].count("startup"), 1)

    @staticmethod
    def _source(port: int) -> str | None:
        try:
            return json.loads(get(port, "/api/setup/jellyfin")[1])["source"]
        except (OSError, ValueError):
            return None


if __name__ == "__main__":
    unittest.main()
