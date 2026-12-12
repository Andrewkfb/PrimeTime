"""HTTP server and router replacing Hummingbird 2.28 (Python-only module).

Built on `http.server.ThreadingHTTPServer`; every request runs on its own thread. The behavior follows what the Swift
server does with Hummingbird's defaults, checked against a running Swift server:

- Routing is Hummingbird's trie: paths split on `/` with empty segments ignored (so `//health/` matches `health`),
  literal segments win over `:param` captures, case-sensitive, raw (percent-encoded) segments. HEAD is not routed
  to GET handlers. An unknown path or method is a 404 with an empty body.
- A handler takes a `Request` and returns: a `Response` (passed through), `None` (204, Swift `Optional.none`), an
  `http.HTTPStatus` (an empty response with that status), `str` (`text/plain; charset=utf-8`), `bytes`
  (`application/octet-stream`), or anything `swiftjson` encodes (dataclasses, dicts, lists...), which becomes
  `200 application/json; charset=utf-8` whatever the method.
- `HTTPError(status, message)` becomes `{"error":{"message":…}}` with that status; without a message the body is
  empty. Any other exception is a 500 with an empty body, logged to stderr by exception type only.
- Responses carry `Date` and no `Server` header. Bodies are bytes (with `Content-Length`) or any iterable of bytes,
  streamed as is when the response sets `Content-Length` and with chunked encoding otherwise.
- `FileMiddleware` serves static files like Hummingbird's `FileMiddleware` (see its docstring).
"""
from __future__ import annotations

import email.utils
import errno
import os
import re
import socket
import socketserver
import stat
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from primetime import swiftjson
from primetime.util import swift_int

__all__ = [
    "FileMiddleware",
    "HTTPError",
    "Headers",
    "MAX_UPLOAD_SIZE",
    "Parameters",
    "Query",
    "Request",
    "Response",
    "Router",
    "RouterGroup",
    "Server",
    "UnixServer",
    "percent_decode",
]

#: Hummingbird's default `maxUploadSize`, used by `Request.body`, `json()` and `decode()`.
MAX_UPLOAD_SIZE = 2 * 1024 * 1024

Handler = Callable[["Request"], Any]
Middleware = Callable[["Request", Callable[["Request"], "Response"]], "Response"]


# MARK: Errors and responses


class HTTPError(Exception):
    """Hummingbird `HTTPError`: a status, optional extra headers and an optional message for the JSON body."""

    def __init__(self, status: int, message: str | None = None, headers: Iterable[tuple[str, str]] | None = None):
        super().__init__(status, message)
        self.status = int(status)
        self.message = message
        self.headers = list(headers or [])

    def __str__(self) -> str:  # Hummingbird's description, for logs.
        phrase = _phrase(self.status)
        return f"HTTPError: {phrase}" + (f", {self.message}" if self.message is not None else "")

    def response(self) -> Response:
        if self.message is None:
            return Response(self.status, self.headers)
        response = Response.json({"error": {"message": self.message}}, status=self.status)
        response.headers.extend(self.headers)
        return response


class Response:
    """An HTTP response. `headers` is an ordered list of `(name, value)`; `body` is bytes or an iterable of bytes."""

    __slots__ = ("status", "headers", "body")

    def __init__(self, status: int = 200, headers: Iterable[tuple[str, str]] | dict[str, str] | None = None,
                 body: bytes | bytearray | memoryview | Iterable[bytes] = b""):
        self.status = int(status)
        if isinstance(headers, dict):
            headers = headers.items()
        self.headers: list[tuple[str, str]] = [(str(name), str(value)) for name, value in (headers or [])]
        self.body = body

    @classmethod
    def json(cls, value: Any, status: int = 200) -> Response:
        """Hummingbird's JSON response: `Content-Type: application/json; charset=utf-8` and `Content-Length`."""
        data = swiftjson.encode_bytes(value)
        return cls(status, [("Content-Type", "application/json; charset=utf-8"),
                            ("Content-Length", str(len(data)))], data)

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        return next((value for key, value in self.headers if key.lower() == lowered), None)


def to_response(result: Any) -> Response:
    """Swift `ResponseGenerator`: turns what a handler returned into a `Response`."""
    if isinstance(result, Response):
        return result
    if result is None:
        return Response(HTTPStatus.NO_CONTENT)
    if isinstance(result, HTTPStatus):
        return Response(result)
    if isinstance(result, str):
        data = result.encode("utf-8")
        return Response(200, [("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(data)))], data)
    if isinstance(result, (bytes, bytearray, memoryview)):
        data = bytes(result)
        return Response(200, [("Content-Type", "application/octet-stream"), ("Content-Length", str(len(data)))], data)
    return Response.json(result)


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


# MARK: Requests


class Headers:
    """Request headers: case-insensitive lookup that keeps every field line."""

    __slots__ = ("_items",)

    def __init__(self, items: Iterable[tuple[str, str]] = ()):
        self._items = [(str(name), str(value)) for name, value in items]

    def get(self, name: str, default: str | None = None) -> str | None:
        lowered = name.lower()
        for key, value in self._items:
            if key.lower() == lowered:
                return value
        return default

    def get_all(self, name: str) -> list[str]:
        lowered = name.lower()
        return [value for key, value in self._items if key.lower() == lowered]

    def __getitem__(self, name: str) -> str:
        value = self.get(name)
        if value is None:
            raise KeyError(name)
        return value

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self.get(name) is not None

    def items(self) -> list[tuple[str, str]]:
        return list(self._items)

    def __repr__(self) -> str:  # Values may hold secrets: show names only.
        return f"Headers({[key for key, _ in self._items]!r})"


class Query:
    """Query parameters parsed like Hummingbird's `URI.queryParameters`: split on `&`, keys kept raw, values
    percent-decoded (`+` stays `+`), a parameter without `=` has the value `""`."""

    __slots__ = ("_items",)

    def __init__(self, query: str | None):
        items: list[tuple[str, str]] = []
        if query is not None:
            for part in query.split("&"):
                key, equals, value = part.partition("=")
                if not equals:
                    items.append((part, ""))
                else:
                    decoded = percent_decode(value)
                    items.append((key, value if decoded is None else decoded))
        self._items = items

    def get(self, name: str) -> str | None:
        return next((value for key, value in self._items if key == name), None)

    def get_int(self, name: str) -> int | None:
        """Swift `queryParameters.get(name, as: Int.self)`: None when missing or not an Int."""
        return swift_int(self.get(name))

    def get_all(self, name: str) -> list[str]:
        return [value for key, value in self._items if key == name]

    def __contains__(self, name: object) -> bool:
        return any(key == name for key, _ in self._items)

    def items(self) -> list[tuple[str, str]]:
        return list(self._items)


class Parameters(dict[str, str]):
    """Path parameters (`:id`), raw as they appeared in the path, like Hummingbird's `context.parameters`."""

    def get_int(self, name: str) -> int | None:
        return swift_int(self.get(name))

    def require(self, name: str) -> str:
        value = self.get(name)
        if value is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Expected parameter does not exist")
        return value

    def require_int(self, name: str) -> int:
        """Swift `context.parameters.require(name, as: Int.self)`, with Hummingbird's 400 messages."""
        raw = self.require(name)
        value = swift_int(raw)
        if value is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, f"Parameter '{raw}' can not be converted to the expected type (Int)")
        return value


class Request:
    """One HTTP request. `path` is the raw path without the query; `params` holds path parameters."""

    def __init__(self, method: str, target: str, headers: Headers | dict[str, str] | None = None,
                 body: _BodyReader | bytes | None = None, client_address: Any = None):
        if not isinstance(headers, Headers):
            headers = Headers((headers or {}).items())
        self.method = method.upper()
        self.target = target
        self.path, self.query_string = _split_target(target)
        self.query = Query(self.query_string)
        self.headers = headers
        self.params = Parameters()
        self.client_address = client_address
        self._reader = body if isinstance(body, _BodyReader) else None
        self._body: bytes | None = body if isinstance(body, bytes) else (None if self._reader else b"")

    @property
    def body(self) -> bytes:
        """The request body, up to `MAX_UPLOAD_SIZE` (413 when larger)."""
        return self.read_body(MAX_UPLOAD_SIZE)

    def read_body(self, limit: int) -> bytes:
        """Swift `request.body.collect(upTo: limit)`: the whole body, or `HTTPError(413)` when it is larger."""
        if self._body is None:
            assert self._reader is not None
            self._body = self._reader.read_all(limit)
        if len(self._body) > limit:
            raise HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return self._body

    def json(self) -> Any:
        """The body parsed as JSON; 400 with Hummingbird's message when it is not valid JSON."""
        try:
            return swiftjson.loads(self.body)
        except swiftjson.DecodeError as error:
            raise HTTPError(HTTPStatus.BAD_REQUEST, str(error)) from None

    def decode(self, cls: Any) -> Any:
        """Hummingbird `request.decode(as:context:)`: the body decoded as `cls`, or a 400 whose message names the
        problem the way Hummingbird does (e.g. "Coding key `url` not found.")."""
        try:
            return swiftjson.decode(cls, swiftjson.loads(self.body))
        except swiftjson.DecodeError as error:
            raise HTTPError(HTTPStatus.BAD_REQUEST, str(error)) from None

    def __repr__(self) -> str:
        return f"Request({self.method} {self.path})"


def _split_target(target: str) -> tuple[str, str | None]:
    """Hummingbird `URI`: path up to `?`, query up to `#`. An absolute-form target drops scheme and authority."""
    if not target.startswith("/") and "://" in target:
        rest = target.split("://", 1)[1]
        cut = min((index for index in (rest.find("/"), rest.find("?")) if index >= 0), default=len(rest))
        target = rest[cut:]
    path, question, query = target.partition("?")
    path = path.split("#", 1)[0]
    if not question:
        return path or "/", None
    return path or "/", query.split("#", 1)[0]


def percent_decode(value: str) -> str | None:
    """Swift `removingURLPercentEncoding`: None for a malformed escape or bytes that are not UTF-8."""
    if "%" not in value:
        return value
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        return None
    try:
        raw = value.encode("utf-8", "surrogateescape")
        return urllib.parse.unquote_to_bytes(raw).decode("utf-8")
    except UnicodeError:
        return None


class _BodyReader:
    """Reads a request body (Content-Length or chunked) from the connection on demand."""

    def __init__(self, rfile: Any, length: int | None, chunked: bool):
        self.rfile = rfile
        self.remaining = length or 0
        self.chunked = chunked
        self.done = not chunked and not length
        self.failed = False

    def read_all(self, limit: int) -> bytes:
        if self.done:
            return b""
        if not self.chunked:
            if self.remaining > limit:
                raise HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            data = self._read(self.remaining)
            self.remaining = 0
            self.done = True
            return data
        parts: list[bytes] = []
        total = 0
        while True:
            line = self.rfile.readline(65537)
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                self.failed = True
                raise HTTPError(HTTPStatus.BAD_REQUEST) from None
            if size == 0:
                while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                    pass
                self.done = True
                return b"".join(parts)
            total += size
            if total > limit:
                self.failed = True
                raise HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            parts.append(self._read(size))
            self.rfile.readline(65537)

    def discard(self, limit: int) -> bool:
        """Skips an unread body (up to `limit` bytes) so the connection can be reused. False when it is larger,
        malformed or the connection failed; the server then closes the connection."""
        if self.done:
            return True
        if self.failed:
            return False
        try:
            if not self.chunked:
                if self.remaining > limit:
                    return False
                while self.remaining > 0:
                    data = self.rfile.read(min(self.remaining, 65536))
                    if not data:
                        return False
                    self.remaining -= len(data)
                self.done = True
                return True
            self.read_all(limit)
            return True
        except (HTTPError, OSError):
            return False

    def _read(self, size: int) -> bytes:
        data = self.rfile.read(size)
        if len(data) != size:
            self.failed = True
            raise HTTPError(HTTPStatus.BAD_REQUEST)
        return data


# MARK: Router


class _Node:
    __slots__ = ("literals", "captures", "handlers", "pattern")

    def __init__(self) -> None:
        self.literals: dict[str, _Node] = {}
        self.captures: list[tuple[str, _Node]] = []
        self.handlers: dict[str, Handler] | None = None
        self.pattern = ""


def _components(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


class _RouteMethods:
    def on(self, path: str, method: str, handler: Handler) -> Handler:
        raise NotImplementedError

    def get(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "GET", handler)

    def post(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "POST", handler)

    def put(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "PUT", handler)

    def patch(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "PATCH", handler)

    def delete(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "DELETE", handler)

    def head(self, path: str, handler: Handler) -> Handler:
        return self.on(path, "HEAD", handler)

    def group(self, prefix: str = "") -> RouterGroup:
        raise NotImplementedError


class Router(_RouteMethods):
    """Hummingbird `Router` with `BasicRequestContext`.

    Register with `router.get("channels/:id", handler)` and friends; `router.group("api")` prefixes paths.
    Middleware (`router.add_middleware(fn)`, called as `fn(request, next)`) wraps every route and the not-found
    responder, outermost first. Unlike Hummingbird, it also wraps routes registered before it was added.
    """

    def __init__(self) -> None:
        self._root = _Node()
        self._middleware: list[Middleware] = []
        self._chain: Callable[[Request], Response] = self._dispatch

    def on(self, path: str, method: str, handler: Handler) -> Handler:
        node = self._root
        for part in _components(path):
            if "*" in part or part.startswith("{"):
                raise ValueError(f"Unsupported route segment {part!r}; use literal segments and :parameters.")
            if part.startswith(":"):
                name = part[1:]
                child = next((existing for key, existing in node.captures if key == name), None)
                if child is None:
                    child = _Node()
                    node.captures.append((name, child))
            else:
                child = node.literals.get(part)
                if child is None:
                    child = node.literals[part] = _Node()
            node = child
        if node.handlers is None:
            node.handlers = {}
            node.pattern = "/" + "/".join(_components(path))
        node.handlers[method.upper()] = handler
        return handler

    def group(self, prefix: str = "") -> RouterGroup:
        return RouterGroup(self, prefix)

    def add_middleware(self, middleware: Middleware) -> None:
        self._middleware.append(middleware)
        chain: Callable[[Request], Response] = self._dispatch
        for item in reversed(self._middleware):
            chain = (lambda inner, mw: (lambda request: mw(request, inner)))(chain, item)
        self._chain = chain

    def resolve(self, path: str) -> tuple[_Node, Parameters] | None:
        """Finds the node for `path` the way Hummingbird's trie does; None when no route has that path."""
        parts = _components(path)
        params = Parameters()
        if not parts:
            node = self._root
        else:
            node = self._descend(self._root, parts, 0, params)
        if node is None or node.handlers is None:
            return None
        return node, params

    def _descend(self, node: _Node, parts: list[str], index: int, params: Parameters) -> _Node | None:
        component = parts[index]
        last = index == len(parts) - 1
        literal = node.literals.get(component)
        candidates: list[tuple[str | None, _Node]] = [(None, literal)] if literal is not None else []
        candidates.extend(node.captures)
        for name, child in candidates:
            if name is not None:
                params[name] = component
            if last:
                # Hummingbird takes the first match for the last segment, even one without a handler.
                return child
            found = self._descend(child, parts, index + 1, params)
            if found is not None:
                return found
        return None

    def respond(self, request: Request) -> Response:
        """Runs middleware and the matching handler; `HTTPError`s become responses, other errors propagate."""
        try:
            return self._chain(request)
        except HTTPError as error:
            return error.response()

    def _dispatch(self, request: Request) -> Response:
        resolved = self.resolve(request.path)
        if resolved is not None:
            node, params = resolved
            assert node.handlers is not None
            handler = node.handlers.get(request.method)
            if handler is not None:
                request.params = params
                return to_response(handler(request))
        raise HTTPError(HTTPStatus.NOT_FOUND)


class RouterGroup(_RouteMethods):
    """Hummingbird `RouterGroup`: routes registered here get the group's path prefix."""

    def __init__(self, router: Router, prefix: str):
        self.router = router
        self.prefix = "/".join(_components(prefix))

    def on(self, path: str, method: str, handler: Handler) -> Handler:
        return self.router.on(f"{self.prefix}/{path}", method, handler)

    def group(self, prefix: str = "") -> RouterGroup:
        return RouterGroup(self.router, f"{self.prefix}/{prefix}")


# MARK: Static files

# Hummingbird's `MediaType.extensionMap` (2.28).
_MEDIA_TYPES = {
    "aac": "audio/aac", "abw": "application/x-abiword", "arc": "application/x-freearc",
    "azw": "application/vnd.amazon.ebook", "bin": "application/octet-stream", "bmp": "image/bmp",
    "bz": "application/x-bzip", "bz2": "application/x-bzip2", "csh": "application/x-csh", "css": "text/css",
    "csv": "text/csv", "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "eot": "application/vnd.ms-fontobject", "epub": "application/application/epub+zip", "gz": "application/gzip",
    "gif": "image/gif", "htm": "text/html", "html": "text/html", "ico": "image/vnd.microsoft.icon",
    "ics": "text/calendar", "jar": "application/java-archive", "jpeg": "image/jpeg", "jpg": "image/jpeg",
    "js": "text/javascript", "json": "application/json", "jsonld": "application/ld+json", "mid": "audio/midi",
    "midi": "audio/midi", "mjs": "text/javascript", "mp3": "audio/mpeg", "mp4": "video/mp4", "mpeg": "video/mpeg",
    "mpkg": "application/application/vnd.apple.installer+xml", "odp": "application/vnd.oasis.opendocument.presentation",
    "ods": "application/vnd.oasis.opendocument.spreadsheet", "odt": "application/vnd.oasis.opendocument.text",
    "oga": "audio/ogg", "ogv": "video/ogg", "ogx": "application/ogg", "opus": "audio/opus", "otf": "font/otf",
    "png": "image/png", "pdf": "application/pdf", "php": "application/x-httpd-php",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation", "rar": "application/vnd.rar",
    "rtf": "application/rtf", "sh": "application/x-sh", "svg": "image/svg+xml", "swf": "application/x-shockwave-flash",
    "tar": "application/x-tar", "tif": "image/tiff", "tiff": "image/tiff", "ts": "video/mp2t", "ttf": "font/ttf",
    "txt": "text/plain", "vsd": "application/vnd.visio", "wasm": "application/wasm", "wav": "audio/wave",
    "weba": "audio/webm", "webm": "video/webm", "webp": "image/webp", "webmanifest": "application/manifest+json",
    "woff": "font/woff", "woff2": "font/woff2", "xhtml": "application/xhtml+xml", "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xml": "application/xml",
    "zip": "application/zip", "3gp": "video/3gpp", "3g2": "video/3gpp2", "7z": "application/x-7z-compressed",
}

_RANGE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK = 128 * 1024
# Unread request bodies up to this size are skipped to keep the connection; larger ones close it.
_DISCARD_LIMIT = 16 * 1024 * 1024
_INT_MAX = 2**63 - 1


def _extension(path: str) -> str | None:
    index = path.rfind(".")
    return None if index < 0 else path[index + 1:].lower()


def _media_type(path: str) -> str | None:
    extension = _extension(path)
    return None if extension is None else _MEDIA_TYPES.get(extension)


class FileMiddleware:
    """Hummingbird `FileMiddleware(root, cacheControl:, searchForIndexHtml:)` with the local file system.

    It runs when the router (or a route) answers with a 404 `HTTPError` for a GET or HEAD request and serves
    `root/<percent-decoded path>`; when there is no such file the original 404 stands. Paths containing `..` are a
    400, a malformed percent escape a 400 with a message, a directory without a trailing slash a 301 to the
    slashed path, and a directory with one serves its `index.html` (when `search_for_index_html`). Responses carry
    `Content-Length`, `Last-Modified`, a weak `ETag` built from the modification time and size, `Accept-Ranges`,
    `Content-Type` by extension and `Cache-Control` by media type, and support `If-None-Match`,
    `If-Modified-Since`, `Range` and `If-Range` as Hummingbird does.

    `cache_control` lists `(media type pattern, value)` pairs such as `("text/*", "no-cache")`; the first pattern
    matching the file's media type wins.
    """

    def __init__(self, root: str, *, cache_control: Iterable[tuple[str, str]] = (),
                 search_for_index_html: bool = False):
        self.root = root if root.endswith("/") else root + "/"
        self.cache_control = [(pattern.lower(), value) for pattern, value in cache_control]
        self.search_for_index_html = search_for_index_html

    def __call__(self, request: Request, next_responder: Callable[[Request], Response]) -> Response:
        try:
            return next_responder(request)
        except HTTPError as error:
            if error.status != HTTPStatus.NOT_FOUND:
                raise
            return self.serve(request, error)

    def serve(self, request: Request, fallback: HTTPError) -> Response:
        if request.method not in ("GET", "HEAD"):
            raise fallback
        path = percent_decode(request.path)
        if path is None:
            raise HTTPError(HTTPStatus.BAD_REQUEST, "Invalid percent encoding in URL")
        if ".." in path:
            raise HTTPError(HTTPStatus.BAD_REQUEST)
        info = self._stat(path)
        if info is None:
            raise fallback
        if stat.S_ISDIR(info.st_mode):
            if not path.endswith("/"):
                return Response(HTTPStatus.MOVED_PERMANENTLY, [("Location", path + "/")])
            if not self.search_for_index_html:
                raise fallback
            path = path + "index.html"
            info = self._stat(path)
            if info is None:
                raise fallback
        return self._file_response(request, path, info)

    def _file_path(self, path: str) -> str:
        return self.root + (path[1:] if path.startswith("/") else path)

    def _stat(self, path: str) -> os.stat_result | None:
        try:
            return os.stat(self._file_path(path))
        except (OSError, ValueError):
            return None

    def cache_control_header(self, path: str) -> str | None:
        media = _media_type(path)
        if media is None:
            return None
        category, _, subtype = media.partition("/")
        for pattern, value in self.cache_control:
            want_category, _, want_subtype = pattern.partition("/")
            if want_category in (category, "*") and want_subtype in (subtype, "*", ""):
                return value
        return None

    @staticmethod
    def etag(modified: int, size: int) -> str:
        """Hummingbird's weak ETag: "<mtime as Swift Double>-<size>" folded into 16 bytes with XOR."""
        buffer = bytearray(16)
        for index, byte in enumerate(f"{float(modified)!r}-{size}".encode()):
            buffer[index % 16] ^= byte
        return f'W/"{buffer.hex()}"'

    def _file_response(self, request: Request, path: str, info: os.stat_result) -> Response:
        size = info.st_size
        modified = int(info.st_mtime)
        etag = self.etag(modified, size)
        last_modified = email.utils.formatdate(modified, usegmt=True)
        headers = [("Content-Length", str(size)), ("Last-Modified", last_modified), ("ETag", etag),
                   ("Accept-Ranges", "bytes")]
        media = _media_type(path)
        if media is not None:
            headers.append(("Content-Type", media))
        cache = self.cache_control_header(path)
        if cache is not None:
            headers.append(("Cache-Control", cache))

        matches = request.headers.get_all("If-None-Match")
        if matches:
            if etag in matches:
                return Response(HTTPStatus.NOT_MODIFIED, headers)
        else:
            since = request.headers.get("If-Modified-Since")
            if since is not None:
                try:
                    since_seconds = email.utils.parsedate_to_datetime(since).timestamp()
                except (TypeError, ValueError, IndexError):
                    since_seconds = None
                if since_seconds is not None and modified <= since_seconds:
                    return Response(HTTPStatus.NOT_MODIFIED, headers)

        byte_range: tuple[int, int] | None = None
        range_header = request.headers.get("Range")
        if range_header is not None:
            parsed = self._parse_range(range_header)
            if parsed is None:
                raise HTTPError(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "Unable to read range requested from file")
            if_range = request.headers.get("If-Range")
            if if_range is None or if_range in (etag, last_modified):
                lower = max(parsed[0], 0)
                upper = min(parsed[1], size - 1)
                headers.append(("Content-Range", f"bytes {lower}-{upper}/{size}"))
                headers[0] = ("Content-Length", str(upper - lower + 1))
                byte_range = parsed

        if request.method == "HEAD":
            return Response(HTTPStatus.OK, headers)
        file_path = self._file_path(path)
        if byte_range is None:
            return Response(HTTPStatus.OK, headers, self._read(file_path, 0, size - 1) if size > 0 else b"")
        # SWIFT-PARITY: Hummingbird clamps the body to the file but not the headers, so a range starting past the
        # end (`bytes=5000-` on a smaller file) sends a negative Content-Length and the last byte. The server
        # closes such a connection afterwards.
        if size <= 0:
            return Response(HTTPStatus.PARTIAL_CONTENT, headers)
        first = min(max(byte_range[0], 0), size - 1)
        last = min(max(byte_range[1], 0), size - 1)
        return Response(HTTPStatus.PARTIAL_CONTENT, headers, self._read(file_path, first, last))

    @staticmethod
    def _parse_range(header: str) -> tuple[int, int] | None:
        """Hummingbird's `bytes=lower-upper` parser; anything after the first range is ignored."""
        match = _RANGE.match(header)
        if match is None:
            return None
        lower_text, upper_text = match.groups()
        if lower_text == "":
            # SWIFT-PARITY: a suffix range `bytes=-N` is read as `0-N`, not as the last N bytes.
            upper = swift_int(upper_text)
            return None if upper is None else (0, upper)
        lower = swift_int(lower_text)
        if lower is None:
            return None
        if upper_text == "":
            return lower, _INT_MAX
        upper = swift_int(upper_text)
        if upper is None or lower > upper:
            return None
        return lower, upper

    @staticmethod
    def _read(file_path: str, first: int, last: int) -> Iterator[bytes]:
        try:
            handle = open(file_path, "rb")
        except OSError:
            raise HTTPError(HTTPStatus.NOT_FOUND) from None

        def chunks() -> Iterator[bytes]:
            with handle:
                handle.seek(first)
                remaining = last - first + 1
                while remaining > 0:
                    data = handle.read(min(_CHUNK, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data
        return chunks()


# MARK: Server


class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Any

    def setup(self) -> None:
        super().setup()
        self.idle = True
        self.server.track(self, True)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            self.server.track(self, False)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature from http.server
        pass  # Hummingbird logs nothing per request by default; paths and queries may hold secrets.

    def handle_one_request(self) -> None:
        try:
            self.idle = True
            if self.server.closing:
                self.close_connection = True
                return
            self.raw_requestline = self.rfile.readline(65537)
            self.idle = False
            if len(self.raw_requestline) > 65536:
                self.requestline = self.request_version = self.command = ""
                self.send_error(HTTPStatus.REQUEST_URI_TOO_LONG)
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            self.dispatch()
            if self.server.closing:
                self.close_connection = True
        except (TimeoutError, ConnectionError, OSError):
            self.close_connection = True

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # http.server's own errors (malformed requests): an empty body, like Hummingbird's empty HTTPError.
        self.close_connection = True
        try:
            self.wfile.write(_head(int(code), [("Content-Length", "0"), ("Connection", "close")]))
        except OSError:
            pass

    def dispatch(self) -> None:
        target = self.path.encode("latin-1").decode("utf-8", "surrogateescape")
        headers = Headers(self.headers.items())
        length_header = headers.get("Content-Length")
        chunked = "chunked" in (headers.get("Transfer-Encoding") or "").lower()
        length = None
        if length_header is not None and not chunked:
            length = swift_int(length_header.strip())
            if length is None or length < 0:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
        reader = _BodyReader(self.rfile, length, chunked)
        request = Request(self.command, target, headers, reader, self.client_address)
        try:
            response = self.server.router.respond(request)
        except Exception as error:  # noqa: BLE001 - any handler failure is a 500, like Hummingbird
            # Only the type: messages, bodies and headers may contain credentials.
            print(f"PrimeTime: unhandled {type(error).__name__} while handling a request", file=sys.stderr)
            response = Response(HTTPStatus.INTERNAL_SERVER_ERROR)
        if not reader.discard(_DISCARD_LIMIT):
            self.close_connection = True
        self.write_response(response, head=self.command == "HEAD")

    def _write_all(self, data: Any) -> None:
        _send_all(self.connection.send, data)

    def write_response(self, response: Response, head: bool) -> None:
        status = response.status
        headers = list(response.headers)
        body = response.body
        no_body_status = status < 200 or status in (204, 304)
        if no_body_status:
            headers = [(name, value) for name, value in headers if name.lower() != "content-length"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        fixed = isinstance(body, (bytes, bytearray, memoryview))
        declared = next((value for name, value in headers if name.lower() == "content-length"), None)
        chunked = False
        if fixed and declared is None and not no_body_status:
            headers.append(("Content-Length", str(len(body))))
        elif not fixed and declared is None and not no_body_status and not head:
            headers.append(("Transfer-Encoding", "chunked"))
            chunked = True
        if declared is not None and (swift_int(declared) or 0) < 0:
            self.close_connection = True  # See the SWIFT-PARITY note on file ranges.
        if self.close_connection and not any(name.lower() == "connection" for name, _ in headers):
            headers.append(("Connection", "close"))
        try:
            self.wfile.write(_head(status, headers))
            if head or no_body_status:
                return
            if fixed:
                if body:
                    self._write_all(body)
                return
            for chunk in body:  # type: ignore[union-attr]
                if not chunk:
                    continue
                if chunked:
                    self._write_all(b"%x\r\n" % len(chunk) + bytes(chunk) + b"\r\n")
                else:
                    self._write_all(chunk)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True
        except Exception as error:  # noqa: BLE001 - a failing stream ends the connection
            print(f"PrimeTime: response stream failed with {type(error).__name__}", file=sys.stderr)
            self.close_connection = True
        finally:
            close = getattr(body, "close", None)
            if close is not None and not fixed:
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass


def _send_all(send: Callable[[Any], int], data: Any) -> None:
    """Sends `data` with `send` (a socket's `send`, which reports how much it took) in slices of at most
    `_SEND_SLICE` bytes, waiting and retrying when the kernel answers ENOBUFS.

    A single `sendall` of a large body (a 60 MB backup, say) can fail with ENOBUFS on macOS when the kernel cannot
    allocate socket buffers, and `sendall` does not say how much it already sent, so the response was cut short.
    Hummingbird (SwiftNIO) writes in pieces and waits for the socket instead, so the whole body arrives."""
    view = memoryview(data).cast("B")
    offset = 0
    retries = 0
    while offset < len(view):
        try:
            sent = send(view[offset:offset + _SEND_SLICE])
        except OSError as error:
            if error.errno != errno.ENOBUFS or retries >= _SEND_RETRIES:
                raise
            retries += 1
            time.sleep(0.01 * retries)
            continue
        retries = 0
        offset += sent


_SEND_SLICE = 256 * 1024
_SEND_RETRIES = 50


def _head(status: int, headers: list[tuple[str, str]]) -> bytes:
    lines = [f"HTTP/1.1 {status} {_phrase(status)}"]
    lines.extend(f"{name}: {value}" for name, value in headers)
    lines.append(f"Date: {email.utils.formatdate(usegmt=True)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")


class _ConnectionTracking:
    """Shared by the TCP and Unix servers: tracks connections so shutdown can close idle keep-alive ones."""

    router: Router
    closing: bool

    def init_tracking(self, router: Router) -> None:
        self.router = router
        self.closing = False
        self._connections: set[_RequestHandler] = set()
        self._connections_lock = threading.Lock()

    def track(self, handler: _RequestHandler, active: bool) -> None:
        with self._connections_lock:
            if active:
                self._connections.add(handler)
            else:
                self._connections.discard(handler)

    def close_connections(self, timeout: float) -> None:
        self.closing = True
        deadline = time.monotonic() + timeout
        while True:
            with self._connections_lock:
                handlers = list(self._connections)
            if not handlers:
                return
            expired = time.monotonic() >= deadline
            for handler in handlers:
                if handler.idle or expired:
                    try:
                        handler.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            if expired:
                return
            threading.Event().wait(0.02)


class _TCPServer(_ConnectionTracking, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], router: Router):
        self.init_tracking(router)
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        super().__init__(address, _RequestHandler)

    def server_bind(self) -> None:
        # HTTPServer.server_bind would do a reverse DNS lookup (getfqdn); it is not needed.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class _UnixHTTPServer(_ConnectionTracking, socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, router: Router):
        self.init_tracking(router)
        super().__init__(path, _RequestHandler)


class _BaseServer:
    _server: Any

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._serving = False
        self._stopped = False

    def start(self) -> _BaseServer:
        """Serves on a daemon thread and returns once listening."""
        self._serving = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1},
                                        name=type(self).__name__, daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        """Serves on the calling thread until `shutdown()` is called from another thread."""
        self._serving = True
        self._server.serve_forever(poll_interval=0.1)

    def shutdown(self, timeout: float = 5.0) -> None:
        """Stops accepting, closes the listening socket (so the address can be reused at once), closes idle
        keep-alive connections, and gives requests in progress up to `timeout` seconds before closing them too."""
        if self._stopped:
            return
        self._stopped = True
        self._server.closing = True
        if self._serving:
            self._server.shutdown()
        if self._thread is not None:
            self._thread.join()
        self._server.server_close()
        self._server.close_connections(timeout)

    def __enter__(self) -> _BaseServer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.shutdown()


class Server(_BaseServer):
    """Serves a `Router` over TCP (Hummingbird `Application` with `.hostname(host, port:)`). Port 0 picks a free
    port; read it back from `port`."""

    def __init__(self, router: Router, host: str = "127.0.0.1", port: int = 8090):
        super().__init__()
        self._server = _TCPServer((host, port), router)

    @property
    def host(self) -> str:
        return str(self._server.server_address[0])

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])


class UnixServer(_BaseServer):
    """Serves a `Router` on a Unix domain socket (Hummingbird `.unixDomainSocket(path:)`). An existing socket file
    at `path` is replaced (anything else there is an error), and the socket is made mode 0660 once bound, as the
    Swift server does in `onServerRunning`."""

    def __init__(self, router: Router, path: str, mode: int = 0o660):
        super().__init__()
        self.path = path
        try:
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                os.unlink(path)
            else:
                raise OSError(errno.EADDRINUSE, "A file that is not a socket exists at the tuner socket path.")
        except FileNotFoundError:
            pass
        self._server = _UnixHTTPServer(path, router)
        try:
            os.chmod(path, mode)
        except OSError:
            pass  # Swift ignores this failure too (`try?`).

    def shutdown(self, timeout: float = 5.0) -> None:
        super().shutdown(timeout)
        try:
            if stat.S_ISSOCK(os.lstat(self.path).st_mode):
                os.unlink(self.path)
        except OSError:
            pass
