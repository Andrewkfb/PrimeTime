"""Port of `Providers/JellyfinClient.swift` (partial).

Only the transport types the foundation modules need are here so far.
TODO(wave 3): port `JellyfinClient` itself (library reads, `server_version()`, playback, mirrors...).
"""
from __future__ import annotations

import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class HTTPResult:
    """Swift `HTTPResult`: what a transport returns for one request."""

    status: int
    data: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        return next((value for key, value in self.headers.items() if key.lower() == lowered), None)


#: Swift `JellyfinClient.Transport`: sends one request and returns its result, raising on network failure.
#: Tests inject a stub; the default implementations use urllib without following redirects.
Transport = Callable[[urllib.request.Request], HTTPResult]
