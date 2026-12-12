"""Shared fixtures for the Python port's tests (Swift test helpers such as `testDatabase()` and `scratch()`)."""
from __future__ import annotations

import http.client
import os
import shutil
import socket
import tempfile
import unittest
from typing import Any

from primetime import swiftjson
from primetime.database.sqlite import Database
from primetime.web import Router, Server

#: The private NAS copy; tests that read it skip when it is missing and never print its rows.
NAS_DATABASE = "/Users/andrewkfb/Code/.primetime-testdata/nas-20261211/primetime.sqlite"


def test_database() -> Database:
    """Swift `testDatabase()`: a migrated in-memory database."""
    db = Database(":memory:")
    db.migrate()
    return db


test_database.__test__ = False  # type: ignore[attr-defined]  # not a test itself


def scratch(case: unittest.TestCase) -> str:
    """A temporary directory removed when the test finishes (Swift `scratch()` / `scratchDirectory()`)."""
    path = tempfile.mkdtemp(prefix="primetime-test-")
    case.addCleanup(shutil.rmtree, path, True)
    return os.path.realpath(path)


class HTTPResult:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        return next((value for key, value in self.headers if key.lower() == lowered), None)

    def header_names(self) -> list[str]:
        return [key for key, _ in self.headers]

    def json(self) -> Any:
        return swiftjson.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")


class RunningServer:
    """A `Router` served on an ephemeral port for the duration of a test (Swift `Application.test(.router)`)."""

    def __init__(self, case: unittest.TestCase, router: Router):
        self.server = Server(router, "127.0.0.1", 0).start()
        case.addCleanup(self.server.shutdown)
        self.port = self.server.port

    def connection(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)

    def request(self, method: str, path: str, body: bytes | str | None = None,
                headers: dict[str, str] | None = None) -> HTTPResult:
        connection = self.connection()
        try:
            if isinstance(body, str):
                body = body.encode("utf-8")
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return HTTPResult(response.status, response.getheaders(), response.read())
        finally:
            connection.close()

    def raw(self, data: bytes, read_until_close: bool = True) -> bytes:
        """Sends raw bytes and returns everything the server writes until it closes the connection."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(data)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if not read_until_close:
                    break
            return b"".join(chunks)
