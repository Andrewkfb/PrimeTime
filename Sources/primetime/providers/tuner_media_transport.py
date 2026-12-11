"""Port of `Providers/TunerMediaTransport.swift`.

Reads finite byte ranges from Jellyfin so neither urllib nor the response writer buffers a movie. Each downstream
writer holds at most one block at a time. At most 16 sources are open at once; a seventeenth is refused.
"""
from __future__ import annotations

import http.client
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from primetime.providers.no_redirects import no_redirect_opener
from primetime.util import swift_int

if TYPE_CHECKING:
    from primetime.operations.tuner_routes import TunerSourceResponse

__all__ = ["TunerMediaTransport", "TunerTransferError"]

#: Swift `timeoutIntervalForRequest`: the longest wait for any one network operation.
_REQUEST_TIMEOUT = 8.0
#: Swift `timeoutIntervalForResource`: the longest one block's exchange may take.
_RESOURCE_TIMEOUT = 15.0
_READ_SIZE = 64 * 1024


class TunerTransferError(Exception):
    """Swift `TunerTransferError.unavailable`. Carries no URL, header or upstream detail."""

    def __init__(self) -> None:
        super().__init__("unavailable")


class _TunerSourceLease:
    """One of 16 concurrent source slots, released exactly once."""

    _slots = threading.BoundedSemaphore(16)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held = True

    @classmethod
    def acquire(cls) -> _TunerSourceLease | None:
        return cls() if cls._slots.acquire(blocking=False) else None

    def release(self) -> None:
        with self._lock:
            if not self._held:
                return
            self._held = False
        self._slots.release()

    def __del__(self) -> None:  # Swift `deinit`
        try:
            self.release()
        except (AttributeError, ValueError):
            pass


class _TunerBlock:
    def __init__(self, status: int, headers: dict[str, str], data: bytes = b""):
        self.status = status
        self.headers = headers
        self.data = data

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        return next((value for key, value in self.headers.items() if key.lower() == lowered), None)

    @property
    def validator(self) -> str | None:
        tag = self.header("ETag")
        if tag is not None and not tag.startswith("W/"):
            return tag
        return self.header("Last-Modified")

    def matches(self, first: int, last: int, total: int) -> bool:
        return (self.status == 206 and len(self.data) == last - first + 1
                and self.header("Content-Range") == f"bytes {first}-{last}/{total}")


class _SourceBody:
    """The streamed response body (Swift `ResponseBody { writer in ... }`). Holds the lease until the stream finishes
    or is closed; `close()` is also the response's `cancel`."""

    def __init__(self, blocks: Iterator[bytes], lease: _TunerSourceLease):
        self._blocks = blocks
        self._lease = lease

    def __iter__(self) -> Iterator[bytes]:
        try:
            yield from self._blocks
        finally:
            self.close()

    def close(self) -> None:
        try:
            self._blocks.close()  # type: ignore[attr-defined]
        finally:
            self._lease.release()


class TunerMediaTransport:
    block_size = 2 * 1024 * 1024

    @staticmethod
    def open(request: urllib.request.Request) -> TunerSourceResponse:
        """Swift `TunerMediaTransport.open(_:)`. Raises `TunerTransferError` when the source is unavailable."""
        from primetime.operations.tuner_routes import TunerSourceResponse

        lease = _TunerSourceLease.acquire()
        if lease is None:
            raise TunerTransferError()
        streaming = False
        try:
            probe = TunerMediaTransport._fetch(request, 0, 0)
            if probe.status != 206:
                # Only a missing item or an empty file passes through. Anything else (for example a proxy that
                # strips Range and answers 200) must not reach the tuner as a short body.
                if probe.status not in (404, 416):
                    raise TunerTransferError()
                headers: dict[str, str] = {}
                content_range = probe.header("Content-Range")
                if content_range is not None:
                    headers["Content-Range"] = content_range
                return TunerSourceResponse(probe.status, headers, b"")

            content_range = probe.header("Content-Range")
            parts = [part for part in (content_range or "").split("/") if part]
            total = swift_int(parts[-1]) if parts else None
            if content_range is None or total is None or total <= 0 or not probe.matches(0, 0, total):
                raise TunerTransferError()
            requested_range = request.get_header("Range")
            bounds = TunerMediaTransport._bounds(requested_range, total)
            if bounds is None:
                return TunerSourceResponse(416, {"Content-Range": f"bytes */{total}"}, b"")
            first, last = bounds
            headers = {"Accept-Ranges": "bytes",
                       "Content-Type": probe.header("Content-Type") or "application/octet-stream",
                       "Content-Length": str(last - first + 1)}
            if requested_range is not None:
                headers["Content-Range"] = f"bytes {first}-{last}/{total}"
            status = 200 if requested_range is None else 206
            if request.get_method() == "HEAD":
                return TunerSourceResponse(status, headers, b"")
            body = _SourceBody(TunerMediaTransport._blocks(request, probe, first, last, total), lease)
            streaming = True
            return TunerSourceResponse(status, headers, body, cancel=body.close)
        finally:
            if not streaming:
                lease.release()

    @staticmethod
    def _blocks(request: urllib.request.Request, probe: _TunerBlock, first: int, last: int,
                total: int) -> Iterator[bytes]:
        start = first
        while start <= last:
            end = start + min(TunerMediaTransport.block_size - 1, last - start)
            block = probe if (start, end) == (0, 0) else TunerMediaTransport._fetch(request, start, end,
                                                                                   probe.validator)
            if not block.matches(start, end, total) or block.validator != probe.validator:
                raise TunerTransferError()
            yield block.data
            start = end + 1

    @staticmethod
    def _bounds(range: str | None, total: int) -> tuple[int, int] | None:  # noqa: A002 - Swift name
        if range is None:
            return (0, total - 1)
        parts = range[len("bytes="):].split("-")
        if len(parts) != 2:
            return None
        if not parts[0]:
            suffix = swift_int(parts[1])
            if suffix is None or suffix <= 0:
                return None
            return (total - min(suffix, total), total - 1)
        start = swift_int(parts[0])
        if start is None or start < 0 or start >= total:
            return None
        if not parts[1]:
            return (start, total - 1)
        end = swift_int(parts[1])
        if end is None or end < start:
            return None
        return (start, min(end, total - 1))

    @staticmethod
    def _fetch(original: urllib.request.Request, first: int, last: int, validator: str | None = None) -> _TunerBlock:
        """One ranged GET without redirects, cookies, stored credentials or proxies. A non-206 status comes back as
        an empty block; a 206 whose length is not exactly the range is a failure.

        SWIFT-PARITY: URLSession aborts a block whose whole exchange passes 15 seconds; here the deadline is checked
        between reads, each of which can wait up to 8 seconds, so a dribbling upstream can hold a block up to 23 s."""
        headers = {name: value for name, value in original.header_items()
                   if name.lower() not in ("range", "if-range")}
        request = urllib.request.Request(original.full_url, headers=headers, method="GET")
        request.add_header("Range", f"bytes={first}-{last}")
        if validator is not None:
            request.add_header("If-Range", validator)
        length = last - first + 1
        deadline = time.monotonic() + _RESOURCE_TIMEOUT
        response: Any = None
        try:
            try:
                response = no_redirect_opener().open(request, timeout=_REQUEST_TIMEOUT)
            except urllib.error.HTTPError as error:
                response = error  # Any status, including a refused redirect, is a result.
            status = int(response.status if response.status is not None else getattr(response, "code", 0))
            response_headers = dict(response.headers.items()) if response.headers is not None else {}
            if status != 206:
                return _TunerBlock(status, response_headers)
            if swift_int(response.headers.get("Content-Length")) != length:
                raise TunerTransferError()
            chunks: list[bytes] = []
            received = 0
            while True:
                if time.monotonic() > deadline:
                    raise TunerTransferError()
                chunk = response.read(min(_READ_SIZE, length + 1 - received))
                if not chunk:
                    break
                received += len(chunk)
                if received > length:
                    raise TunerTransferError()
                chunks.append(chunk)
            if received != length:
                raise TunerTransferError()
            return _TunerBlock(status, response_headers, b"".join(chunks))
        except TunerTransferError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise TunerTransferError() from None
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:  # noqa: BLE001 - closing is best effort
                    pass
