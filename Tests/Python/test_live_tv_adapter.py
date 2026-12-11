"""Port of `LiveTVAdapterTests.swift`."""
from __future__ import annotations

import threading
import unittest
import urllib.parse

from primetime.app import AppServices, make_router
from primetime.configuration import ConfigurationError, ServerConfiguration
from primetime.operations.live_tv_adapter import AdapterState, LiveTVAdapter
from primetime.operations.tuner_routes import TunerSourceAccess
from primetime.providers.jellyfin_client import HTTPResult
from support import RunningServer, test_database

BASE = "http://tuner.internal:8091"


class LiveTVAdapterTests(unittest.TestCase):
    def test_status_uses_fixed_paths_and_exposes_only_setup_data(self):
        problems: list[str] = []
        lock = threading.Lock()

        def transport(request):
            url = urllib.parse.urlsplit(request.full_url)
            with lock:
                if url.hostname != "tuner.internal" or url.query:
                    problems.append("unexpected host or query")
                if request.get_header("Authorization") is not None or request.get_header("Cookie") is not None:
                    problems.append("credentials sent")
            if url.path == "/discover.json":
                return HTTPResult(200, b'{"ModelNumber":"HDHR-PrimeTime","BaseURL":"http://nas:8091/","TunerCount":2}')
            if url.path == "/lineup.json":
                return HTTPResult(200, b'[{"GuideNumber":"101","GuideName":"Channel",'
                                       b'"URL":"http://source/stream?api_key=ignored"}]')
            if url.path == "/source-status":
                return HTTPResult(200, b'{"sourceAccess":"missing"}')
            with lock:
                problems.append("unexpected adapter probe path")
            return HTTPResult(404)

        services = AppServices(db=test_database(), live_tv_adapter=LiveTVAdapter(BASE, transport))
        response = RunningServer(self, make_router(services)).request(
            "GET", "/api/setup/jellyfin-live-tv?url=http://other.test")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json(), {"adapter": "reachable", "tunerURL": "http://nas:8091", "tunerCount": 2,
                                           "channelCount": 1, "sourceAccess": "missing"})
        self.assertNotIn("ignored", response.text)
        self.assertEqual(problems, [])

    def test_unconfigured_adapter(self):
        response = RunningServer(self, make_router(AppServices(db=test_database()))).request(
            "GET", "/api/setup/jellyfin-live-tv")
        self.assertEqual(response.json(), {"adapter": "notConfigured"})

    def test_status_distinguishes_discovery_from_lineup_and_filters_advertised_urls(self):
        def partial_transport(request):
            if urllib.parse.urlsplit(request.full_url).path == "/discover.json":
                return HTTPResult(200, b'{"ModelNumber":"HDHR-PrimeTime","BaseURL":"http://name:password@nas:8091",'
                                       b'"TunerCount":1}')
            return HTTPResult(503)

        status = LiveTVAdapter(BASE, partial_transport).status()
        self.assertEqual(status.adapter, AdapterState.reachable)
        self.assertEqual(status.tunerCount, 1)
        self.assertIsNone(status.tunerURL)
        self.assertIsNone(status.channelCount)
        self.assertIsNone(status.sourceAccess)
        self.assertEqual(LiveTVAdapter(BASE, lambda _: HTTPResult(302)).status().adapter, AdapterState.unreachable)

        def failing(_):
            raise ConnectionError("refused")
        self.assertEqual(LiveTVAdapter(BASE, failing).status().adapter, AdapterState.unreachable)

        def other_device(request):
            path = urllib.parse.urlsplit(request.full_url).path
            if path == "/discover.json":
                return HTTPResult(200, b'{"ModelNumber":"HDTC-2US","BaseURL":"http://nas","TunerCount":9}')
            return HTTPResult(200, b'{"sourceAccess":"available"}')
        self.assertEqual(LiveTVAdapter(BASE, other_device).status().adapter, AdapterState.unreachable)

        def too_many_tuners(request):
            path = urllib.parse.urlsplit(request.full_url).path
            if path == "/discover.json":
                return HTTPResult(200, b'{"ModelNumber":"HDHR-PrimeTime","BaseURL":"http://nas","TunerCount":9}')
            if path == "/source-status":
                return HTTPResult(200, b'{"sourceAccess":"available"}')
            return HTTPResult(200, b"[]")
        status = LiveTVAdapter(BASE, too_many_tuners).status()
        self.assertEqual((status.tunerURL, status.tunerCount, status.channelCount, status.sourceAccess),
                         ("http://nas", None, 0, TunerSourceAccess("available")))

    def test_configuration_requires_an_origin_and_is_optional(self):
        self.assertIsNone(ServerConfiguration(environment={}).live_tv_adapter_url)
        configured = ServerConfiguration(environment={"PRIMETIME_LIVETV_ADAPTER_URL": "http://adapter:8091/"})
        self.assertEqual(configured.live_tv_adapter_url, "http://adapter:8091")
        for invalid in ["file:///tmp/adapter", "http://nas:8091/discover.json", "http://nas:8091?token=secret"]:
            with self.assertRaises(ConfigurationError) as caught:
                ServerConfiguration(environment={"PRIMETIME_LIVETV_ADAPTER_URL": invalid})
            self.assertNotIn("secret", str(caught.exception))

    def test_origin(self):
        cases = {
            "https://Host.example": "https://Host.example",
            "HTTP://h:1/": "HTTP://h:1",
            "http://h:0": None,
            "http://h:65536": None,
            "http://h:": "http://h",
            "http://h:08091": "http://h:8091",
            "http://h#": None,
            "http://h?": None,
            "http://@h": None,
            "ftp://h": None,
            "http:///": None,
            "not a url": None,
        }
        for value, expected in cases.items():
            self.assertEqual(LiveTVAdapter.origin(value), expected, value)


if __name__ == "__main__":
    unittest.main()
