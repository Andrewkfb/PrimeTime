#!/usr/bin/env python3
"""Read-only pre/post-upgrade checks. Credentials come only from the environment."""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def check():
    base = os.environ['JELLYFIN_URL'].rstrip('/')
    key = os.environ['JELLYFIN_API_KEY']
    user = os.environ['JELLYFIN_USER_ID']
    playback = os.environ.get('JELLYFIN_PLAYBACK_TOKEN')
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError('Invalid Jellyfin base URL')
    opener = urllib.request.build_opener(NoRedirect())

    def get(path, query=None, token=key, headers=None):
        url = base + '/' + path + ('?' + urllib.parse.urlencode(query) if query else '')
        request = urllib.request.Request(url, headers={'Authorization': f'MediaBrowser Token="{token}"', **(headers or {})})
        with opener.open(request, timeout=20) as response:
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError('Response exceeded check limit')
            return response.status, response.headers, data

    def js(path, query=None, token=key):
        return json.loads(get(path, query, token)[2])

    version = js('System/Info/Public')['Version']
    page = js('Items', {'userId': user, 'recursive': 'true', 'includeItemTypes': 'Movie,Episode,Video', 'limit': 1,
                        'fields': 'Path,Genres,Tags,People,Overview,ProviderIds,MediaStreams,MediaSources,DateCreated,SortName,ParentId,OfficialRating,PremiereDate,Studios'})
    items = page['Items']
    if not items:
        raise ValueError('No playable sample item available')
    item = items[0]
    for field in ('Id', 'Name', 'Type', 'Path', 'RunTimeTicks', 'MediaStreams', 'UserData'):
        if field not in item:
            raise ValueError(f'Missing /Items field: {field}')
    if not isinstance(item['MediaStreams'], list) or not item['MediaStreams']:
        raise ValueError('No media stream details')
    for field in ('Played', 'IsFavorite', 'PlaybackPositionTicks'):
        if field not in item['UserData']:
            raise ValueError(f'Missing UserData field: {field}')
    if not playback or playback == key:
        raise ValueError('Set a separate non-admin JELLYFIN_PLAYBACK_TOKEN')
    identity = js('Users/Me', token=playback)
    if identity['Id'] != user or identity['Policy']['IsAdministrator'] or not identity['Policy']['EnableMediaPlayback']:
        raise ValueError('Playback token must belong to the selected non-admin user with playback enabled')
    status, headers, data = get('Videos/' + urllib.parse.quote(item['Id'], safe='') + '/stream.mp4',
                                 {'static': 'true'}, token=playback, headers={'Range': 'bytes=0-15'})
    if status != 206 or len(data) != 16 or not headers.get('Content-Range', '').startswith('bytes 0-15/'):
        raise ValueError('Static stream did not honor the byte range')
    print(json.dumps({'jellyfinVersion': version, 'itemsFields': 'pass', 'userData': 'pass',
                      'nonAdminPlayback': 'pass', 'staticRange': 'pass'}, indent=2))


if __name__ == '__main__':
    try:
        check()
    except urllib.error.HTTPError as error:
        print(f'Check failed: upstream HTTP {error.code}', file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError) as error:
        # Only controlled field/config diagnostics, never URLs, headers or response bodies.
        print(f'Check failed: {type(error).__name__}; verify configuration and required response fields.', file=sys.stderr)
        sys.exit(1)
    except Exception:
        print('Check failed: Jellyfin unavailable or incompatible response.', file=sys.stderr)
        sys.exit(1)
