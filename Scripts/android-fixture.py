#!/usr/bin/env python3
"""Isolated Android UI/playback fixture. Usage: android-fixture.py /path/to/short.mp4 [--port 8092]."""
import argparse
import json
import math
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('media', type=Path)
parser.add_argument('--port', type=int, default=8092)
args = parser.parse_args()
media = args.media.read_bytes()
contracts = Path(__file__).resolve().parents[1] / 'Tests/Contracts'
settings = json.loads((contracts / 'settings.json').read_text())
settings['transition'] = 'none'
channels = [dict(id=n, number=100+n, name=f'Fixture {n:02}', logoURL=f'/api/channels/{n}/logo', favorite=n == 1,
                 groupIDs=[1] if n <= 28 else [2], orderMode='custom', entryCount=2) for n in range(1, 57)]
events = []
user = {100: dict(positionTicks=0, played=False, favorite=False), 101: dict(positionTicks=0, played=False, favorite=False)}

def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z')

def item(identifier):
    return dict(id=identifier, kind='video', title=f'Fixture video {identifier - 99}', playable=True,
                runtimeTicks=80_000_000, **user[identifier])

def airing(channel, start, end, identifier, **kwargs):
    return dict(id=(int(start) % 10_000_000)*100+channel, channelID=channel, start=iso(start), end=iso(end), itemID=identifier,
                kind='video', title=f'Fixture video {identifier - 99}', streamURL=f'http://127.0.0.1:{args.port}/media.mp4',
                airingKind='program', **kwargs)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *unused):
        pass

    def json(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status); self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload))); self.end_headers(); self.wfile.write(payload)

    def do_GET(self):
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)
        now = int(time.time())
        if path == '/health': return self.json(dict(status='ok', milestone='M8 fixture'))
        if path == '/api/channels': return self.json(dict(channels=channels, groups=[dict(id=1, name='First half', channelCount=28), dict(id=2, name='Second half', channelCount=28)]))
        if path == '/api/settings/appletv': return self.json(settings)
        if path == '/api/guide':
            start = int(query['from'][0]); end = int(query['to'][0])
            selected = channels
            if 'numbers' in query:
                low, high = map(int, query['numbers'][0].split('-'))
                selected = [c for c in selected if low <= c['number'] <= high]
            total = len(selected)
            offset = int(query.get('offset', ['0'])[0]); limit = int(query.get('limit', ['20'])[0])
            selected = selected[offset:offset+limit]
            rows = []
            for channel in selected:
                if query.get('raw') == ['1']:
                    airings = [airing(channel['id'], at, at+8, 100+(at//8 % 2)) for at in range(start//8*8, end, 8)]
                    if channel['id'] == 2:
                        airings = []
                        for at in range(start//21*21, end, 21):
                            airings.extend([airing(2, at, at+3, 100, inPoint=1, outPoint=4),
                                            dict(airing(2, at+3, at+13, 101, inPoint=1, outPoint=3, loop=True), airingKind='fallback'),
                                            airing(2, at+13, at+21, 100)])
                else:
                    airings = [dict(airing(channel['id'], start, start+3600, 100), title='Fixture playback · two alternating videos'),
                               dict(airing(channel['id'], start+3600, end, 101), title='Next fixture block')]
                rows.append(dict(channel=channel, airings=airings))
            return self.json(dict(to=iso(end), totalChannels=total, channels=rows) | {'from': iso(start)})
        if path == '/api/now':
            channel = next(c for c in channels if c['id'] == int(query['id'][0]))
            at = now//8*8
            return self.json(dict(channel=channel, current=airing(channel['id'], at, at+8, 100+(at//8%2)), next=airing(channel['id'], at+8, at+16, 100+((at//8+1)%2))))
        if path == '/api/ondemand': return self.json(dict(shelves=[dict(title='Videos', items=[item(100), item(101)])]))
        if path.startswith('/api/ondemand/video/'):
            identifier = int(path.rsplit('/', 1)[1])
            return self.json(dict(item=item(identifier), streamURL=f'http://127.0.0.1:{args.port}/media.mp4', children=[], similar=[item(101 if identifier == 100 else 100)], channels=[], numberedCourse=False))
        if path == '/events': return self.json(events)
        if path == '/media.mp4':
            start, end = 0, len(media)-1
            requested = self.headers.get('Range')
            if requested:
                bounds = requested.removeprefix('bytes=').split('-')
                start = int(bounds[0] or 0); end = min(int(bounds[1]) if bounds[1] else end, end)
                if start > end:
                    self.send_response(416); self.send_header('Content-Range', f'bytes */{len(media)}'); self.end_headers(); return
            self.send_response(206 if requested else 200); self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes'); self.send_header('Content-Length', str(end-start+1))
            if requested: self.send_header('Content-Range', f'bytes {start}-{end}/{len(media)}')
            self.end_headers()
            try: self.wfile.write(media[start:end+1])
            except (BrokenPipeError, ConnectionResetError): pass
            return
        return self.json({}, 404)

    def do_PUT(self): self.write_request()
    def do_POST(self): self.write_request()
    def write_request(self):
        path = urlparse(self.path).path
        data = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or '{}')
        events.append(dict(path=path, data=data))
        if path == '/api/settings/appletv': settings.update(data); return self.json(settings)
        if path.startswith('/api/channels/') and path.endswith('/favorite'):
            channel = next(c for c in channels if c['id'] == int(path.split('/')[3]))
            channel.update(data); return self.json(channel)
        if path.endswith('/playback'):
            identifier = int(path.split('/')[4]); user[identifier]['positionTicks'] = data['positionTicks']; user[identifier]['played'] = data['ended']
        if path.endswith('/favorite'):
            identifier = int(path.split('/')[4]); user[identifier]['favorite'] = data['favorite']; return self.json(item(identifier))
        self.json({})

print(f'Android fixture at http://127.0.0.1:{args.port} (56 channels; no real provider or credentials)', flush=True)
ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
