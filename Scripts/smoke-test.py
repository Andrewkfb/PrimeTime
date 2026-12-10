#!/usr/bin/env python3
import contextlib
import http.client
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


@contextlib.contextmanager
def server(binary, jellyfin=None, tuner_socket=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JELLYFIN_", "PRIMETIME_"))}
    config_dir = tempfile.mkdtemp(prefix="primetime-smoke-")
    env.update(PRIMETIME_HOST="127.0.0.1", PRIMETIME_PORT=str(port), PRIMETIME_CONFIG_DIR=config_dir)
    if jellyfin:
        env.update(JELLYFIN_URL=jellyfin, JELLYFIN_API_KEY="fixture-key")
    env["PRIMETIME_TUNER_SOCKET"] = tuner_socket or str(Path(config_dir) / "source.sock")
    with subprocess.Popen([binary], env=env, cwd=config_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Server exited before becoming healthy")
                try:
                    if get(base + "/health")[0] == 200:
                        break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.05)
            else:
                raise RuntimeError("Server did not become healthy")
            yield base
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            shutil.rmtree(config_dir, ignore_errors=True)


class JellyfinFixture(http.server.BaseHTTPRequestHandler):
    status = 200
    body = b'[{"ItemId":"movies","Name":"Movies","CollectionType":"movies"}]'
    requests = []
    source = bytes(range(256)) * 8193
    ranges = []
    redirect_source = False
    tuner_case = False

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Authorization")))
        if self.path == "/jellyfin/Videos/tuner-item/stream?static=true":
            self.serve_source()
            return
        body = type(self).body
        if type(self).tuner_case and self.path.startswith("/jellyfin/Items?"):
            body = b'{"Items":[],"TotalRecordCount":0}'
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        if type(self).status == 302:
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirect-target")
        self.end_headers()
        self.wfile.write(body)

    def serve_source(self):
        if type(self).redirect_source:
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirect-target")
            self.end_headers()
            return
        first, last = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
        assert 0 <= first <= last < len(self.source)
        type(self).ranges.append((first, last))
        self.send_response(206)
        self.send_header("Content-Type", "video/x-matroska")
        self.send_header("Content-Length", str(last - first + 1))
        self.send_header("Content-Range", f"bytes {first}-{last}/{len(self.source)}")
        self.end_headers()
        self.wfile.write(self.source[first:last + 1])

    def log_message(self, *_):
        pass


def hardening_smoke(binary, base):
    status, body = get(base + "/api/system/status")
    assert status == 200 and json.loads(body)["logging"] == "ok"
    _, playout = get(base + "/api/playout")
    active = str(Path(json.loads(playout)["databasePath"]).parent)
    with tempfile.TemporaryDirectory(prefix="primetime-restore-smoke-") as folder:
        archive = Path(folder) / "backup.json"
        status, body = get(base + "/api/system/backup")
        assert status == 200 and json.loads(body)["formatVersion"] == 1
        archive.write_bytes(body)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("JELLYFIN_", "PRIMETIME_"))}
        env["PRIMETIME_CONFIG_DIR"] = active
        refused = subprocess.run([binary, "restore", str(archive)], env=env, capture_output=True)
        assert refused.returncode != 0 and b"Stop it before restoring" in refused.stderr
        env["PRIMETIME_CONFIG_DIR"] = str(Path(folder) / "fresh")
        restored = subprocess.run([binary, "restore", str(archive)], env=env, capture_output=True)
        assert restored.returncode == 0, "Fresh-install restore failed"
        assert (Path(folder) / "fresh" / "primetime.sqlite").is_file()


class SocketHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def tuner_smoke(binary, upstream):
    with tempfile.TemporaryDirectory(prefix="pt-socket-") as folder:
        socket_path = str(Path(folder) / "source.sock")
        with server(binary, upstream, socket_path) as base:
            for _ in range(50):
                if json.loads(get(base + "/api/library/sync")[1]).get("lastSuccessAt"):
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("Disposable startup sync did not finish")
            _, playout = get(base + "/api/playout")
            with sqlite3.connect(json.loads(playout)["databasePath"]) as db:
                db.execute("INSERT INTO channels (id, number, name, created_at, updated_at) VALUES (1, 101, 'Fixture', '', '')")
                db.execute("""
                    INSERT INTO items (id, provider_id, kind, title, sort_title, synced_at, runtime_ticks)
                    VALUES (1, 'tuner-item', 'movie', 'Fixture', 'Fixture', 'fixture', 600000000)
                    """)
                now = int(time.time())
                db.execute("INSERT INTO airings (id, channel_id, start, end, item_id, seq_index) VALUES (1, 1, ?, ?, 1, 0)",
                           (now - 10, now + 90))

            def request(path, method="GET", media_range=None):
                with contextlib.closing(SocketHTTPConnection(socket_path)) as connection:
                    connection.request(method, path, headers={"Range": media_range} if media_range else {})
                    with connection.getresponse() as response:
                        return response.status, response.headers, response.read()

            for _ in range(50):
                if Path(socket_path).exists() and Path(socket_path).stat().st_mode & 0o777 == 0o660:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("Tuner socket never became ready")
            for private_path in ("/v1/channels/1/now", "/v1/source-status"):
                assert get(base + private_path)[0] == 404
            for public_path in ("/api/now?id=1", "/api/guide", "/api/guide.xml"):
                status, body = get(base + public_path)
                assert status == 200
                assert all(field not in body for field in (b"streamURL", b"sourcePath", b"fixture-key"))
            status, _, body = request("/v1/channels/1/now")
            source_path = json.loads(body)["current"]["sourcePath"]
            assert status == 200 and get(base + source_path)[0] == 404
            status, headers, body = request(source_path, media_range="bytes=17-")
            assert status == 206 and body == JellyfinFixture.source[17:]
            assert headers["Content-Range"] == f"bytes 17-{len(JellyfinFixture.source) - 1}/{len(JellyfinFixture.source)}"
            assert sum(first != last for first, last in JellyfinFixture.ranges) == 2
            status, headers, body = request(source_path, "HEAD", "bytes=-16")
            assert status == 206 and headers["Content-Length"] == "16" and not body
            status, _, body = request(source_path, media_range="bytes=-16")
            assert status == 206 and body == JellyfinFixture.source[-16:]
            assert request(source_path, media_range=f"bytes={len(JellyfinFixture.source)}-")[0] == 416
            assert json.loads(request("/v1/source-status")[2])["sourceAccess"] == "available"
            JellyfinFixture.redirect_source = True
            try:
                assert request(source_path)[0] == 502
            finally:
                JellyfinFixture.redirect_source = False
            assert not any(path.startswith("/redirect-target") for path, _ in JellyfinFixture.requests)


def main():
    binary = os.environ.get("PRIMETIME_BINARY", str(Path(__file__).resolve().parents[1] / ".build/debug/PrimeTimeServer"))
    with server(binary) as base:
        hardening_smoke(binary, base)
        status, body = get(base + "/health")
        assert status == 200 and json.loads(body)["jellyfinConfigured"] is False
        assert get(base + "/jellyfin/ping")[0] == 503
        assert get(base + "/unknown")[0] == 404
    fixture = http.server.ThreadingHTTPServer(("127.0.0.1", 0), JellyfinFixture)
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    try:
        with server(binary, f"http://127.0.0.1:{fixture.server_port}/jellyfin") as base:
            status, body = get(base + "/jellyfin/ping")
            assert status == 200 and json.loads(body)["libraries"][0]["id"] == "movies"
            # The startup library sync also calls the fixture, so check the ping's request is among them.
            assert ("/jellyfin/Library/VirtualFolders", 'MediaBrowser Token="fixture-key"') in JellyfinFixture.requests
            assert all(auth == 'MediaBrowser Token="fixture-key"' for _, auth in JellyfinFixture.requests)
            for upstream_status, upstream_body in [(401, b"fixture-key"), (200, b"invalid JSON"), (302, b"")]:
                JellyfinFixture.status, JellyfinFixture.body = upstream_status, upstream_body
                status, body = get(base + "/jellyfin/ping")
                assert status == 502 and b"fixture-key" not in body
            assert not any(path.startswith("/redirect-target") for path, _ in JellyfinFixture.requests), \
                "The API key request followed a redirect"
        JellyfinFixture.status, JellyfinFixture.body = 200, b'[]'
        JellyfinFixture.tuner_case = True
        tuner_smoke(binary, f"http://127.0.0.1:{fixture.server_port}/jellyfin")
        assert all(auth == 'MediaBrowser Token="fixture-key"' for _, auth in JellyfinFixture.requests)
    finally:
        fixture.shutdown()
        fixture.server_close()
        thread.join()
    print("PASS: backup/restore, system status, library connection, private tuner socket, bounded ranges and redirect refusal")


if __name__ == "__main__":
    main()
