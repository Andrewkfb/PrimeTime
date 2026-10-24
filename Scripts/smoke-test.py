#!/usr/bin/env python3
import contextlib
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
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
def server(binary, jellyfin=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JELLYFIN_", "PRIMETIME_"))}
    config_dir = tempfile.mkdtemp(prefix="primetime-smoke-")
    env.update(PRIMETIME_HOST="127.0.0.1", PRIMETIME_PORT=str(port), PRIMETIME_CONFIG_DIR=config_dir)
    if jellyfin:
        env.update(JELLYFIN_URL=jellyfin, JELLYFIN_API_KEY="fixture-key")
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

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Authorization")))
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        if type(self).status == 302:
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirect-target")
        self.end_headers()
        self.wfile.write(type(self).body)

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
    finally:
        fixture.shutdown()
        fixture.server_close()
        thread.join()
    print("PASS: backup/restore and active-server lock, system status, live HTTP health, unconfigured state, 404, library decoding, base path/auth header, upstream failures, redirect refusal")


if __name__ == "__main__":
    main()
