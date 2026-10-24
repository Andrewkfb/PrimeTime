"""Resolve a configured creator's current HLS URL for PrimeTime on the internal network."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import streamlink


def choose_stream(streams, quality):
    if quality == "best":
        return streams.get("best")
    limit = 1080 if quality == "1080p" else 720
    choices = []
    for name, stream in streams.items():
        height = name.split("p", 1)[0]
        if height.isdigit() and int(height) <= limit:
            choices.append((int(height), "60" in name, stream))
    if choices:
        return max(choices, key=lambda item: (item[0], item[1]))[2]
    return streams.get("best")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Query strings can carry expiring stream tokens; never log them.
        pass

    def do_GET(self):
        path = urlparse(self.path)
        if path.path == "/health":
            self.reply(200, {"version": streamlink.__version__})
            return
        if path.path != "/resolve":
            self.reply(404, {"error": "Not found"})
            return
        values = parse_qs(path.query)
        url = values.get("url", [""])[0]
        quality = values.get("quality", ["best"])[0]
        parsed = urlparse(url)
        allowed = parsed.hostname in {"www.twitch.tv", "twitch.tv", "www.youtube.com", "youtube.com"}
        if parsed.scheme != "https" or not allowed or quality not in {"best", "1080p", "720p"}:
            self.reply(400, {"error": "Invalid creator URL or quality"})
            return
        try:
            stream = choose_stream(streamlink.streams(url), quality)
            if stream is None:
                self.reply(503, {"error": "No live stream available"})
                return
            self.reply(200, {"url": stream.url})
        except Exception:
            self.reply(503, {"error": "Stream resolution failed"})

    def reply(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
