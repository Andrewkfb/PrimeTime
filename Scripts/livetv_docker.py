"""Linux Docker fixtures for test-jellyfin-live-tv.py."""
import base64
from http.client import HTTPMessage
import json
import os
import subprocess
import uuid


def docker(*args, env=None, check=True):
    result = subprocess.run(["docker", *map(str, args)], env=env, capture_output=True, timeout=300)
    if check and result.returncode:
        # Arguments, stdout and stderr may include generated credentials.
        raise RuntimeError(f"Docker {args[0]} exited with status {result.returncode}")
    return result


def output(*args, env=None):
    return docker(*args, env=env).stdout.decode().strip()


def container_port(name, port):
    port_line = output("port", name, f"{port}/tcp")
    host, bound = port_line.split(":")
    if host != "127.0.0.1":
        raise RuntimeError("Expected a loopback-only Docker port")
    return f"http://{host}:{bound}"


def ffmpeg_version(image):
    return output("run", "--rm", "--entrypoint", "ffmpeg", image, "-version").splitlines()[0]


class Network:
    def __init__(self):
        self.name = "primetime-ci-" + uuid.uuid4().hex[:12]
        docker("network", "create", self.name)

    def stop(self):
        docker("network", "rm", self.name, check=False)


class JellyfinContainer:
    def __init__(self, image, network, media):
        self.name = network.name + "-jellyfin"
        docker("run", "-d", "--rm", "--name", self.name, "--network", network.name, "--network-alias", "jellyfin",
               "--publish", "127.0.0.1::8096", "--mount", f"type=bind,src={media},dst=/media,readonly", image)

    def alive(self):
        return output("inspect", "--format", "{{.State.Running}}", self.name) == "true"

    def stop(self):
        docker("stop", "-t", "5", self.name, check=False)


def make_config(path):
    path.mkdir()
    os.chown(path, 10001, 10001)
    path.chmod(0o750)


def copy_config(source, destination):
    """Copy a stopped config tree, including the file owners and protected credentials."""
    subprocess.run(["cp", "-a", str(source), str(destination)], check=True, capture_output=True)


class Standalone:
    def __init__(self, image, network, config, connection):
        self.name = network.name + "-old"
        env = dict(os.environ, **connection)
        settings = [argument for name in connection for argument in ("--env", name)]
        docker("run", "-d", "--rm", "--name", self.name, "--network", network.name, "--publish", "127.0.0.1:8090:8090",
               "--mount", f"type=bind,src={config},dst=/config", *settings, image, env=env)

    def stop(self):
        docker("stop", self.name, check=False)


# Use the tuner's own UID/GID and socket mount to make private requests. No socket is exposed to the host.
UDS_CLIENT = """
import base64, contextlib, http.client, json, socket, sys
class Client(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.sock.connect("/run/primetime-tuner/source.sock")
method, path, headers, limit = sys.argv[1:]
with contextlib.closing(Client("localhost")) as conn:
    conn.request(method, path, headers=json.loads(headers))
    response = conn.getresponse()
    data = response.read(int(limit))
    print(json.dumps([response.status, response.getheaders(), base64.b64encode(data).decode()]))
"""


class Compose:
    pt = "http://127.0.0.1:8090"
    tuner = "http://127.0.0.1:8091"
    jellyfin_pt = "http://primetime:8090"
    jellyfin_tuner = "http://jellyfin-live-tv:8091"

    def __init__(self, image, image_id, compose, work, network, config, connection):
        self.image_id = image_id
        self.config = config
        self.env = dict(connection, **{
            "PRIMETIME_IMAGE": image,
            "PRIMETIME_CONFIG_DIR": str(config),
            "PRIMETIME_BIND_IP": "127.0.0.1",
        })
        # Only the advertised URLs and Docker network are overridden. Jellyfin reaches the
        # normal Compose services on the private bridge, while the test client uses loopback.
        override = work / "acceptance.compose.yml"
        legacy_env = ""
        if "JELLYFIN_PLAYBACK_TOKEN" in connection:
            legacy_env = """  primetime:
    environment:
      JELLYFIN_PLAYBACK_TOKEN: ${JELLYFIN_PLAYBACK_TOKEN}
"""
        override.write_text(f"""services:
{legacy_env}  jellyfin-live-tv:
    environment:
      PRIMETIME_PUBLIC_URL: {self.jellyfin_pt}
      LIVETV_PUBLIC_URL: {self.jellyfin_tuner}
networks:
  default:
    external: true
    name: {network.name}
""")
        self.command = ("compose", "--env-file", "/dev/null", "-p", network.name, "-f", compose, "-f", override)

    def start(self):
        docker(*self.command, "up", "-d", "--no-build", "--pull", "never", env=self.env)
        for service, port in (("primetime", 8090), ("jellyfin-live-tv", 8091)):
            cid = self.service_id(service)
            actual = output("inspect", "--format", "{{.Image}}", cid)
            if actual != self.image_id:
                raise RuntimeError(f"{service} started with a different image ID")
            if container_port(cid, port) != f"http://127.0.0.1:{port}":
                raise RuntimeError(f"{service} has an unexpected host port")

    def service_id(self, service):
        return output(*self.command, "ps", "-q", service, env=self.env)

    def exec(self, service, *args):
        return output(*self.command, "exec", "-T", service, *args, env=self.env)

    def socket_mode(self):
        return self.exec("primetime", "stat", "-c", "%a", "/run/primetime-tuner/source.sock")

    def request(self, method, path, headers=None, limit=8 * 1024 * 1024):
        status, fields, body = json.loads(self.exec("jellyfin-live-tv", "python", "-c", UDS_CLIENT,
                                                   method, path, json.dumps(headers or {}), str(limit)))
        headers = HTTPMessage()
        for name, value in fields:
            headers[name] = value
        return status, headers, base64.b64decode(body)

    def encoders(self):
        return int(self.exec("jellyfin-live-tv", "python", "-c",
                             "from pathlib import Path\n"
                             "def encoder(path):\n"
                             "    try: return path.read_text().strip() == 'ffmpeg'\n"
                             "    except FileNotFoundError: return False\n"
                             "print(sum(encoder(p) for p in Path('/proc').glob('[0-9]*/comm')))"))

    def logs(self):
        for service in ("primetime", "jellyfin-live-tv"):
            result = docker(*self.command, "logs", "--no-color", service, env=self.env)
            yield service, (result.stdout + result.stderr).decode(errors="replace")
        for log in self.config.rglob("*.jsonl"):
            yield log.name, log.read_text(errors="replace")

    def stop(self):
        docker(*self.command, "down", "--volumes", "--timeout", "5", env=self.env, check=False)
