"""Port of `Providers/NoRedirects.swift`: outgoing requests never follow redirects."""
from __future__ import annotations

import urllib.request
from typing import Any


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect, so a 3xx comes back to the caller as its own status (an `HTTPError`)."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def no_redirect_opener() -> urllib.request.OpenerDirector:
    """An opener that follows no redirects, sends no cookies or stored credentials, and ignores proxy settings
    from the environment (Swift used an ephemeral `URLSession` with `NoRedirects`)."""
    return urllib.request.build_opener(NoRedirects(), urllib.request.ProxyHandler({}))
