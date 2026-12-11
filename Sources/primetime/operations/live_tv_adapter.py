"""Port of `Operations/LiveTVAdapter.swift`: the setup page's view of the bundled HDHomeRun-compatible tuner."""
from __future__ import annotations

import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from primetime import swiftjson
from primetime.operations.tuner_routes import TunerSourceAccess
from primetime.providers.jellyfin_client import HTTPResult, Transport
from primetime.providers.no_redirects import no_redirect_opener
from primetime.util import URLComponents

if TYPE_CHECKING:
    from primetime.web import Request, RouterGroup


class AdapterState(StrEnum):
    notConfigured = "notConfigured"
    unreachable = "unreachable"
    reachable = "reachable"


@dataclass
class LiveTVViewingStatus:
    adapter: AdapterState
    tunerURL: str | None = None
    tunerCount: int | None = None
    channelCount: int | None = None
    sourceAccess: TunerSourceAccess | None = None


@dataclass
class _Discovery:
    ModelNumber: str
    BaseURL: str
    TunerCount: int


@dataclass
class _Channel:
    GuideNumber: str
    GuideName: str


@dataclass
class _SourceStatus:
    sourceAccess: TunerSourceAccess


_MAX_RESPONSE = 1_000_000
_REQUEST_TIMEOUT = 2.0
_RESOURCE_TIMEOUT = 3.0


def network_transport(request: urllib.request.Request) -> HTTPResult:
    """The adapter's network transport: 2 s per network operation, 3 s for the whole response, no redirects,
    no cookies or credentials. Bodies are read up to one byte past the 1 MB limit."""
    deadline = time.monotonic() + _RESOURCE_TIMEOUT
    try:
        response = no_redirect_opener().open(request, timeout=_REQUEST_TIMEOUT)
    except urllib.error.HTTPError as error:
        error.close()
        return HTTPResult(status=error.code)
    with response:
        chunks: list[bytes] = []
        total = 0
        while total <= _MAX_RESPONSE:
            if time.monotonic() > deadline:
                raise TimeoutError("adapter response took too long")
            chunk = response.read(min(65536, _MAX_RESPONSE + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return HTTPResult(status=response.status, data=b"".join(chunks), headers=dict(response.headers.items()))


class LiveTVAdapter:
    """Probes only the deployment-configured adapter's fixed discovery and lineup paths."""

    def __init__(self, base_url: str, transport: Transport | None = None):
        self.base_url = base_url
        self.transport: Transport = transport or network_transport

    @staticmethod
    def origin(value: str) -> str | None:
        """An HTTP(S) URL with nothing but scheme, host and port (path empty or `/`), returned without the path;
        None for anything else."""
        parts = URLComponents.parse(value)
        if (parts is None or (parts.scheme or "").lower() not in ("http", "https") or not parts.host
                or parts.user is not None or parts.password is not None or parts.query is not None
                or parts.fragment is not None or parts.path not in ("", "/")
                or (parts.port is not None and not 1 <= parts.port <= 65535)):
            return None
        # SWIFT-PARITY: `URLComponents.url` re-serializes the port as a number ("h:08091" -> "h:8091", "h:" -> "h").
        return f"{parts.scheme}://{parts.host}" + (f":{parts.port}" if parts.port is not None else "")

    def status(self) -> LiveTVViewingStatus:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="live-tv-adapter") as pool:
            lineup = pool.submit(self._read, list[_Channel], "lineup.json")
            source = pool.submit(self._read, _SourceStatus, "source-status")
            discovery = self._read(_Discovery, "discover.json")
            if discovery is None or discovery.ModelNumber != "HDHR-PrimeTime":
                return LiveTVViewingStatus(adapter=AdapterState.unreachable)
            source_status = source.result()
            channels = lineup.result()
        return LiveTVViewingStatus(
            adapter=AdapterState.reachable,
            tunerURL=self.origin(discovery.BaseURL),
            tunerCount=discovery.TunerCount if 1 <= discovery.TunerCount <= 4 else None,
            channelCount=None if channels is None else len(channels),
            sourceAccess=None if source_status is None else source_status.sourceAccess)

    def _read(self, kind: Any, path: str) -> Any:
        request = urllib.request.Request(self.base_url.rstrip("/") + "/" + path, headers={"Accept": "application/json"})
        try:
            result = self.transport(request)
        except Exception:  # noqa: BLE001 - Swift `try?`: any failure means "no answer"
            return None
        if result.status != 200 or len(result.data) > _MAX_RESPONSE:
            return None
        try:
            return swiftjson.decode(kind, swiftjson.loads(result.data))
        except swiftjson.DecodeError:
            return None


def add_live_tv_viewing_route(api: RouterGroup, services: Any) -> None:
    """Swift `addLiveTVViewingRoute`: GET `setup/jellyfin-live-tv` (uses `services.live_tv_adapter`)."""

    def viewing_status(_: Request) -> LiveTVViewingStatus:
        adapter = getattr(services, "live_tv_adapter", None)
        if adapter is None:
            return LiveTVViewingStatus(adapter=AdapterState.notConfigured)
        return adapter.status()

    api.get("setup/jellyfin-live-tv", viewing_status)
