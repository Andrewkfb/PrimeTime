#!/usr/bin/env python3
"""Read-only Jellyfin compatibility check for PrimeTime (Jellyfin Live TV release).

Environment:
  JELLYFIN_URL      Jellyfin base URL (required)
  JELLYFIN_API_KEY  the one server-side API key PrimeTime uses (required)
  JELLYFIN_PERSONAL_USER_ID  optional: account for favorites and watch history.
                            It may be an administrator. Without it, only metadata is checked.

Only GET/HEAD requests are sent, all with the API key, never following redirects. The output
contains pass/fail fields, counts and codec names only: no URLs, IDs, names, paths, headers,
tokens or response bodies.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

FIELDS = ("Path,Genres,Tags,People,Overview,ProviderIds,MediaStreams,MediaSources,DateCreated,SortName,"
          "ParentId,OfficialRating,PremiereDate,Studios,Container")
REQUIRED_ITEM_FIELDS = ("Id", "Name", "Type", "Path", "RunTimeTicks", "MediaStreams")
USER_DATA_FIELDS = ("Played", "IsFavorite", "PlaybackPositionTicks")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class CheckFailed(Exception):
    """Carries a fixed, credential-free message."""


def check():
    base = os.environ.get('JELLYFIN_URL', '').rstrip('/')
    key = os.environ.get('JELLYFIN_API_KEY', '')
    user = os.environ.get('JELLYFIN_PERSONAL_USER_ID', os.environ.get('JELLYFIN_USER_ID', '')).strip() or None
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise CheckFailed('JELLYFIN_URL must be an HTTP(S) base URL without credentials, query or fragment')
    if not key.strip() or any(c in key for c in '\r\n"'):
        raise CheckFailed('Set JELLYFIN_API_KEY to the API key PrimeTime uses')
    if user and not all(c.isalnum() or c == '-' for c in user):
        raise CheckFailed('JELLYFIN_PERSONAL_USER_ID must be a Jellyfin user ID')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(path, query=None, method='GET', headers=None, limit=2_000_000):
        url = base + '/' + path + ('?' + urllib.parse.urlencode(query) if query else '')
        req = urllib.request.Request(url, method=method,
                                     headers={'Authorization': f'MediaBrowser Token="{key}"', **(headers or {})})
        try:
            with opener.open(req, timeout=30) as response:
                data = response.read(limit + 1)
                status, response_headers = response.status, response.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, b''
        if len(data) > limit:
            raise CheckFailed(f'{path.split("/")[0]} response exceeded the check limit')
        return status, response_headers, data

    def js(path, query=None, step=None):
        status, _, data = request(path, query)
        if status != 200:
            raise CheckFailed(f'{step or path.split("/")[0]} returned HTTP {status}')
        try:
            return json.loads(data)
        except ValueError:
            raise CheckFailed(f'{step or path.split("/")[0]} returned invalid JSON') from None

    result = {}
    result['jellyfinVersion'] = js('System/Info/Public', step='Public system info').get('Version')
    info = js('System/Info', step='System info (API key)')
    result['apiKey'] = 'pass' if info.get('Version') else 'fail'

    query = {'recursive': 'true', 'includeItemTypes': 'Movie,Episode,Video', 'limit': 5, 'fields': FIELDS}
    page = js('Items', query, step='Library items (metadata only)')
    items = page.get('Items') or []
    if not items:
        raise CheckFailed('No movie, episode or video items are visible to the API key')
    missing = sorted({f for item in items for f in REQUIRED_ITEM_FIELDS if f not in item})
    if missing:
        raise CheckFailed('Missing /Items fields: ' + ', '.join(missing))
    result['itemFields'] = 'pass'
    result['itemsChecked'] = len(items)

    if user:
        identity = js(f'Users/{user}', step='Selected account')
        result['selectedAccount'] = 'pass'
        result['selectedAccountIsAdministrator'] = bool((identity.get('Policy') or {}).get('IsAdministrator'))
        page = js('Items', {**query, 'userId': user}, step='Library items (selected account)')
        user_items = page.get('Items') or []
        absent = sorted({f for item in user_items for f in USER_DATA_FIELDS if f not in (item.get('UserData') or {})})
        if not user_items or absent:
            raise CheckFailed('Missing UserData fields for the selected account: ' + (', '.join(absent) or 'no items'))
        result['userData'] = 'pass'
    else:
        result['selectedAccount'] = 'none (metadata only)'

    # Static byte ranges with the API key: the tuner's private source path depends on them.
    formats = []
    for item in items:
        streams = item.get('MediaStreams') or []
        video = next((s for s in streams if s.get('Type') == 'Video'), {})
        audio = next((s for s in streams if s.get('Type') == 'Audio'), {})
        path = 'Videos/' + urllib.parse.quote(item['Id'], safe='') + '/stream'
        status, headers, data = request(path, {'static': 'true'}, headers={'Range': 'bytes=0-15'}, limit=1024)
        content_range = headers.get('Content-Range', '') if headers else ''
        start_ok = status == 206 and len(data) == 16 and content_range.startswith('bytes 0-15/')
        size = content_range.rsplit('/', 1)[-1]
        mid_ok = False
        if start_ok and size.isdigit() and int(size) > 64:
            middle = int(size) // 2
            status, headers, data = request(path, {'static': 'true'}, headers={'Range': f'bytes={middle}-{middle + 15}'},
                                            limit=1024)
            mid_ok = (status == 206 and len(data) == 16
                      and (headers.get('Content-Range', '') if headers else '').startswith(f'bytes {middle}-{middle + 15}/'))
        formats.append({'container': item.get('Container'), 'video': video.get('Codec'), 'videoTag': video.get('CodecTag'),
                        'audio': audio.get('Codec'), 'staticRange': 'pass' if start_ok and mid_ok else 'fail'})
    result['items'] = formats
    result['staticRange'] = 'pass' if all(f['staticRange'] == 'pass' for f in formats) else 'fail'
    if result['staticRange'] != 'pass':
        print(json.dumps(result, indent=2))
        raise CheckFailed('API-key static stream did not honor byte ranges for every sampled item')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        check()
    except CheckFailed as error:
        print(f'Check failed: {error}.', file=sys.stderr)
        sys.exit(1)
    except Exception as error:  # noqa: BLE001 - never print URLs, headers or bodies
        print(f'Check failed: {type(error).__name__}; Jellyfin unavailable or incompatible response.', file=sys.stderr)
        sys.exit(1)
