"""Port of the configuration and health cases in `ServerTests.swift`, plus the shared helpers in `util.py`."""
from __future__ import annotations

import os
import re
import sqlite3
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from primetime import app
from primetime.app import AppServices, make_router, require_provider, seconds_until_next_nightly_run, upstream
from primetime.configuration import ConfigurationError, JellyfinConfiguration, JellyfinSource, ServerConfiguration
from primetime.database.migrations import MIGRATIONS
from primetime.providers.credential_store import PersonalAccount
from primetime.providers.jellyfin_client import HTTPResult, JellyfinClient
from primetime.util import URLComponents, iso8601, iso_now, same_jellyfin_id, swift_int, trim_whitespace
from primetime.web import HTTPError
from support import RunningServer, scratch, test_database


class ConfigurationTests(unittest.TestCase):
    def test_configuration_without_jellyfin_and_invalid_values(self):
        config = ServerConfiguration(environment={})
        self.assertIsNone(config.jellyfin)
        self.assertEqual(config.jellyfin_source, JellyfinSource.none)
        self.assertEqual(config.host, "127.0.0.1")
        self.assertEqual(config.port, 8090)
        self.assertEqual(config.database_path, "data/primetime.sqlite")
        self.assertEqual(config.public_directory, "Public")
        self.assertIsNone(config.webhook_secret)
        self.assertIsNone(config.fanart_key)
        self.assertEqual(config.tuner_socket, "/run/primetime-tuner/source.sock")
        for path in ["", "relative.sock", "/invalid\nfile", "/" + "x" * 104, "/zero\u200bwidth"]:
            with self.assertRaises(ConfigurationError):
                ServerConfiguration(environment={"PRIMETIME_TUNER_SOCKET": path})
        for port in ["0", "65536", "", " 80", "80x", "http"]:
            with self.assertRaises(ConfigurationError) as caught:
                ServerConfiguration(environment={"PRIMETIME_PORT": port})
            self.assertEqual(str(caught.exception), "PRIMETIME_PORT must be between 1 and 65535.")
        self.assertEqual(ServerConfiguration(environment={"PRIMETIME_PORT": "+80"}).port, 80)
        with self.assertRaises(ConfigurationError):
            ServerConfiguration(environment={"JELLYFIN_URL": "http://nas:8096"})
        for url in ["file:///tmp/key", "http://name:password@nas", "http://nas?api_key=secret", "http://nas/#fragment",
                    "http://nas?", "http://@nas", "http://", "http:///x", "http:nas", "http://na s", " http://nas",
                    "http://nas:80x", "http://[::1"]:
            with self.assertRaises(ConfigurationError, msg=url) as caught:
                JellyfinConfiguration(url, "secret")
            self.assertEqual(str(caught.exception), "Set both JELLYFIN_URL (an HTTP(S) base URL) and JELLYFIN_API_KEY.")
        for key in ['se"cret', "a\nb", "a\rb", " \u3000", ""]:
            with self.assertRaises(ConfigurationError):
                JellyfinConfiguration("http://nas", key)
        with self.assertRaises(ConfigurationError) as caught:
            JellyfinConfiguration("http://nas", "k", personal_account=PersonalAccount(user_id="a/b"))
        self.assertEqual(str(caught.exception), "JELLYFIN_PERSONAL_USER_ID must be a Jellyfin user ID.")
        full = ServerConfiguration(environment={
            "JELLYFIN_URL": "http://nas:8096", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER_ID": "abc123",
            "PRIMETIME_CONFIG_DIR": "/config", "PRIMETIME_WEBHOOK_SECRET": "s",
        })
        self.assertEqual(full.jellyfin.personal_user_id, "abc123")
        self.assertEqual(full.jellyfin_source, JellyfinSource.environment)
        self.assertEqual(full.database_path, "/config/primetime.sqlite")
        self.assertEqual(full.webhook_secret, "s")
        self.assertNotIn("k", repr(full.jellyfin).replace("JellyfinConfiguration", ""))

    def test_jellyfin_urls_are_kept_as_given(self):
        for url in ["http://nas:8096/jellyfin/", "HTTPS://NAS", "http://[::1]:8096", "http://nas/a b", "http://nés",
                    "http://a_b.c", "http://nas:99999", "http://nas:"]:
            self.assertEqual(JellyfinConfiguration(url, "k").base_url, url)

    def test_other_settings(self):
        config = ServerConfiguration(environment={
            "PRIMETIME_HOST": "0.0.0.0", "PRIMETIME_PORT": "9000", "PRIMETIME_CONFIG_DIR": "",
            "PRIMETIME_PUBLIC_DIR": "/app/Public", "FANART_API_KEY": " \tkey\n", "PRIMETIME_WEBHOOK_SECRET": "",
            "PRIMETIME_TUNER_SOCKET": "/tmp/t.sock"})
        self.assertEqual((config.host, config.port, config.config_directory, config.public_directory),
                         ("0.0.0.0", 9000, "data", "/app/Public"))
        self.assertEqual((config.fanart_key, config.webhook_secret, config.tuner_socket), ("key", None, "/tmp/t.sock"))
        self.assertIsNone(ServerConfiguration(environment={"FANART_API_KEY": " "}).fanart_key)

    def test_personal_account_inheritance(self):
        config = JellyfinConfiguration("http://nas", "k", personal_account=PersonalAccount(user_id=" AAAA-1111 ", name="kid"),
                                       previous_user_id="aaaa1111")
        self.assertEqual((config.personal_user_id, config.personal_account.name, config.inherits_personal_data),
                         ("AAAA-1111", "kid", True))
        cleared = JellyfinConfiguration("http://nas", "k", personal_account=PersonalAccount(user_id=" ", name="kid"),
                                        previous_user_id="x")
        self.assertEqual((cleared.personal_account, cleared.inherits_personal_data), (PersonalAccount(None, None), False))
        self.assertIsNone(JellyfinConfiguration("http://nas", "k").personal_account)


class HealthTests(unittest.TestCase):
    def test_health_and_unconfigured_jellyfin(self):
        services = AppServices(db=test_database())
        server = RunningServer(self, make_router(services))
        response = server.request("GET", "/health")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.text, '{"status":"ok","milestone":"Phase 1","sqliteVersion":"%s","schemaVersion":%d,'
                                        '"jellyfinConfigured":false}' % (sqlite3.sqlite_version, len(MIGRATIONS)))
        self.assertEqual(server.request("GET", "/jellyfin/ping").status, 503)
        self.assertEqual(server.request("POST", "/api/library/sync").status, 503)

    def test_ping_lists_libraries_and_sanitizes_errors(self):
        config = JellyfinConfiguration("http://nas", "test-secret")
        provider = JellyfinClient(config, lambda _: HTTPResult(
            200, b'[{"ItemId":"1","Name":"Movies","CollectionType":"movies"}]'))
        server = RunningServer(self, make_router(AppServices(db=test_database(), provider=provider)))
        response = server.request("GET", "/jellyfin/ping")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["libraries"][0]["name"], "Movies")

        def failing(_):
            raise ConfigurationError("test-secret http://private-nas/media")
        server = RunningServer(self, make_router(AppServices(db=test_database(),
                                                             provider=JellyfinClient(config, failing))))
        for uri in ["/jellyfin/ping", "/api/library/test"]:
            body = server.request("GET", uri).text
            self.assertNotIn("test-secret", body)
            self.assertNotIn("private-nas", body)
        self.assertEqual(server.request("GET", "/jellyfin/ping").status, 502)

    def test_health_reports_a_provider(self):
        services = AppServices(db=test_database(), provider=object())
        self.assertTrue(RunningServer(self, make_router(services)).request("GET", "/health").json()["jellyfinConfigured"])

    def test_static_files_are_served_when_configured(self):
        root = scratch(self)
        with open(os.path.join(root, "index.html"), "w") as handle:
            handle.write("<!doctype html>")
        server = RunningServer(self, make_router(AppServices(db=test_database(), public_directory=root)))
        index = server.request("GET", "/")
        self.assertEqual((index.status, index.text, index.header("Cache-Control")), (200, "<!doctype html>", "no-cache"))
        unserved = RunningServer(self, make_router(AppServices(db=test_database())))
        self.assertEqual(unserved.request("GET", "/").status, 404)

    def test_provider_helpers(self):
        with self.assertRaises(HTTPError) as caught:
            require_provider(None)
        self.assertEqual(caught.exception.status, 503)
        self.assertTrue(caught.exception.message.startswith("Jellyfin is not connected."))

        def leaking():
            raise ValueError("secret-key http://private-nas/media")
        with self.assertRaises(HTTPError) as caught:
            upstream(leaking)
        self.assertEqual((caught.exception.status, caught.exception.message),
                         (502, "Jellyfin connection failed. Check its address, API key and availability."))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(upstream(lambda: 5), 5)

    def test_seconds_until_next_nightly_run(self):
        zone = ZoneInfo("America/New_York")
        with mock.patch.dict(os.environ, {"TZ": "America/New_York"}):
            self.assertEqual(seconds_until_next_nightly_run(datetime(2026, 12, 11, 2, 0, tzinfo=zone)), 3600)
            self.assertEqual(seconds_until_next_nightly_run(datetime(2026, 12, 11, 3, 0, tzinfo=zone)), 86400)
            # The night clocks go back is 25 hours long.
            self.assertEqual(seconds_until_next_nightly_run(datetime(2026, 10, 31, 3, 0, tzinfo=zone)), 90000)

    def test_nightly_run_is_at_three_am(self):
        """Swift `nightlyRunIsAtThreeAM` (SyncTests), with an explicit zone."""
        zone = ZoneInfo("America/New_York")
        self.assertEqual(seconds_until_next_nightly_run(datetime(2026, 10, 20, 22, tzinfo=zone), zone), 5 * 3600)
        self.assertEqual(seconds_until_next_nightly_run(datetime(2026, 10, 21, 2, 30, tzinfo=zone), zone), 30 * 60)

    def test_nightly_run_across_daylight_saving_changes(self):
        """Values from Swift `Calendar.nextDate(after:matching: 3:00, matchingPolicy: .nextTime)` in New York."""
        zone = ZoneInfo("America/New_York")
        cases = [
            # Spring forward (2027-03-14, 2:00 EST -> 3:00 EDT): the night is an hour shorter.
            (datetime(2027, 3, 13, 22, tzinfo=zone), 4 * 3600),
            (datetime(2027, 3, 13, 3, tzinfo=zone), 23 * 3600),
            (datetime(2027, 3, 14, 1, 59, 59, tzinfo=zone), 1),
            (datetime(2027, 3, 14, 3, tzinfo=zone), 24 * 3600),
            # Fall back (2026-11-01, 2:00 EDT -> 1:00 EST): the night is an hour longer.
            (datetime(2026, 10, 31, 22, tzinfo=zone), 6 * 3600),
            (datetime(2026, 11, 1, 1, 30, tzinfo=zone), 2.5 * 3600),  # the first 1:30 (EDT)
            (datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=zone), 1.5 * 3600),  # the second 1:30 (EST)
            (datetime(2026, 11, 1, 3, tzinfo=zone), 24 * 3600),
        ]
        for now, expected in cases:
            self.assertEqual(seconds_until_next_nightly_run(now, zone), expected, now)
            self.assertEqual(seconds_until_next_nightly_run(now.timestamp(), zone), expected, now)
        # Where 3:00 itself is skipped (Helsinki springs forward 3:00 EET -> 4:00 EEST), `.nextTime` takes the
        # first moment after the gap.
        helsinki = ZoneInfo("Europe/Helsinki")
        evening = datetime(2027, 3, 27, 22, tzinfo=helsinki)
        after_gap = datetime(2027, 3, 28, 4, tzinfo=helsinki)
        self.assertEqual(seconds_until_next_nightly_run(evening, helsinki), after_gap.timestamp() - evening.timestamp())
        self.assertEqual(seconds_until_next_nightly_run(evening, helsinki), 5 * 3600)


class MainTests(unittest.TestCase):
    def test_usage_and_lock_errors_exit_with_a_message(self):
        root = scratch(self)
        environment = {"PRIMETIME_CONFIG_DIR": root, "PRIMETIME_TUNER_SOCKET": "/tmp/pt-test.sock"}
        with mock.patch.dict(os.environ, environment), mock.patch("sys.stderr") as stderr:
            self.assertEqual(app.main(["primetime", "bogus"]), 1)
        self.assertIn("Usage: PrimeTimeServer restore BACKUP.json", "".join(c.args[0] for c in stderr.write.call_args_list))


class UtilTests(unittest.TestCase):
    def test_iso_dates(self):
        self.assertRegex(iso_now(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(iso8601(1765432109.9), "2025-12-11T05:48:29Z")  # Swift ISO8601DateFormatter truncates

    def test_same_jellyfin_id(self):
        self.assertTrue(same_jellyfin_id("AAAA-1111-bbbb", "aaaa1111BBBB"))
        self.assertFalse(same_jellyfin_id("aaaa1111", "aaaa1112"))

    def test_swift_int_and_trimming(self):
        self.assertEqual([swift_int(v) for v in ["5", "+5", "-5", " 5", "5.0", "", "٥", "9223372036854775808"]],
                         [5, 5, -5, None, None, None, None, None])
        self.assertEqual(trim_whitespace("\u00a0 x \n\u3000"), "x")
        self.assertEqual(trim_whitespace("\x1cx"), "\x1cx")

    def test_url_components_follow_foundation(self):
        # Measured with URLComponents(string:) on macOS.
        parsed = URLComponents.parse("HTTP://Adapter:8091/")
        self.assertEqual((parsed.scheme, parsed.host, parsed.port, parsed.path), ("HTTP", "Adapter", 8091, "/"))
        self.assertEqual(URLComponents.parse("http://nas?").query, "")
        self.assertEqual(URLComponents.parse("http://nas#").fragment, "")
        self.assertEqual(URLComponents.parse("http://@nas").user, "")
        self.assertEqual(URLComponents.parse("http://user:@nas").password, "")
        self.assertEqual(URLComponents.parse("http://[::1]:80/").host, "[::1]")
        self.assertIsNone(URLComponents.parse("http://nas:").port)
        for invalid in ["http://na s", "http://[::1", "http://nas:80x", "http://nas:+80", "http://nas:-1", " http://nas"]:
            self.assertIsNone(URLComponents.parse(invalid), invalid)
        self.assertIsNone(URLComponents.parse("http:nas").host)
        self.assertTrue(re.match(r"^$", URLComponents.parse("http://").host))


if __name__ == "__main__":
    unittest.main()
