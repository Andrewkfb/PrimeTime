# Jellyfin Live TV adapter

An optional tuner that makes PrimeTime channels watchable inside Jellyfin's Live TV section, following the [Tunarr setup pattern](https://tunarr.com/configure/clients/jellyfin/). It presents an HTTP HDHomeRun-compatible tuner, an optional M3U playlist, and links to PrimeTime's existing XMLTV guide. No Jellyfin plugin is required.

The adapter consumes PrimeTime's existing APIs. It does not own schedules, access the database, edit Jellyfin metadata, or report watched progress. PrimeTime's Apple TV, Android TV and Fire TV apps still play directly from Jellyfin. Stopping the adapter has no effect on those apps.

## Enable

First configure PrimeTime normally, sync the library, create channels, and confirm that its separate non-admin playback token is verified. The adapter receives only the verified playback URLs already issued by PrimeTime; **do not give it `JELLYFIN_API_KEY` or another admin credential**.

### GHCR tester install or upgrade

Use the release copy of `docker-compose.ghcr.yml` in your install directory. It needs only Docker Compose and the published images. Set `PRIMETIME_BIND_IP` to the host's LAN IP and `PRIMETIME_CONFIG_DIR` to the absolute path of its persistent config directory, writable by UID/GID 10001. In `.env`, set `PRIMETIME_TAG` to a released `sha-<seven-character-commit>` tag shared by PrimeTime, Streamlink and the adapter. The default is `latest`. Use a confirmed shared tag for a test whose build needs to be reproducible.

Once the adapter image at `ghcr.io/andrewkfb/primetime-jellyfin-live-tv` is available to your registry account, validate, pull and start the profile:

```sh
docker compose -f docker-compose.ghcr.yml --profile jellyfin-live-tv config --quiet
docker compose -f docker-compose.ghcr.yml --profile jellyfin-live-tv pull
docker compose -f docker-compose.ghcr.yml --profile jellyfin-live-tv up -d
```

For an upgrade, keep the same install directory, Compose project name, persistent config, private `.env` and LAN IP. Back up stopped PrimeTime config before upgrading, and record the old and new image tags. Replace the Compose file, update `PRIMETIME_TAG` and run the same commands. Keeping the LAN IP keeps the advertised tuner URL. If the adapter package is private, use an account granted read access to the package and authenticate locally with `docker login ghcr.io`.

To disable the adapter, stop it with `docker compose -f docker-compose.ghcr.yml --profile jellyfin-live-tv stop jellyfin-live-tv` and remove or disable its tuner in Jellyfin.

### Local source build

From the `docker` directory, with the normal private Compose environment loaded:

```sh
docker compose -f docker-compose.yml -f docker-compose.live-tv.yml \
  --profile jellyfin-live-tv up -d --build jellyfin-live-tv
```

The overlay is opt-in: the normal Compose file neither builds nor starts this adapter. It publishes port **8091** on `PRIMETIME_BIND_IP`. No media/config volumes or provider secrets are mounted in the adapter. Jellyfin must reach both that LAN address and PrimeTime on port **8090**. The adapter must reach PrimeTime and the media addresses in `JELLYFIN_PLAYBACK_URL` (or `JELLYFIN_URL` if no playback override exists).

## Add to Jellyfin

In PrimeTime, **Channels → Watch in Jellyfin** opens these steps after you save a channel. Its status check shows the last playback-user verification, whether PrimeTime can reach the adapter, its configured capacity and the number of channels the adapter lists. Confirm tuner import, guide mapping and actual playback in Jellyfin.

1. Open **Dashboard → Live TV → Tuner Devices → Add**.
2. Choose **HDHomeRun** and enter `http://NAS-LAN-IP:8091` manually. UDP/SSDP auto-detection is not implemented; using the address is the supported setup path. Leave hardware-transcoding options off; this is a software adapter.
3. Under **TV Guide Data Providers**, add **XMLTV** with `http://NAS-LAN-IP:8090/api/guide.xml?days=7` as the file/URL.
4. Apply that guide to the PrimeTime tuner. With multiple tuners, avoid assigning overlapping guides to every tuner. Save, refresh guide data, and check channel mappings. XMLTV IDs are `primetime.<channel database ID>` and remain stable when a channel is renumbered. HDHomeRun imports channel numbers/names; if Jellyfin does not match automatically, use **Map Channels** to pair them with the corresponding XMLTV entries.
5. Open **Home → Live TV** in Jellyfin. Confirm channel names/numbers and program listings, then tune a channel and let it cross a program boundary.

Alternatively choose an **M3U Tuner** and use `http://NAS-LAN-IP:8091/channels.m3u`, with the same XMLTV URL. Its `tvg-id` values explicitly match the XMLTV IDs. HDHomeRun is the preferred first acceptance path: Tunarr documents program-boundary stability issues with Jellyfin's M3U path when Jellyfin neither remuxes nor transcodes the stream.

The advertised addresses are configured, not inferred from request headers. `/discover.json`, `/lineup.json`, `/lineup_status.json`, `/channels.m3u` and `/health` are read-only. `/` returns the setup addresses. Discovery, lineup and playlist contain no media credentials. Channel URLs are `/stream/<channel database ID>.ts`.

## Playback and resource use

Only an active tuner request runs FFmpeg. Each request uses one tuner slot and one encoder, default **one slot**; `LIVETV_TUNERS=1..4` changes the cap after restart. Jellyfin may share a tuner stream between its viewers; separate incoming requests consume separate slots. Excess requests get HTTP 503. Slots and subprocesses are released on disconnect, failure and shutdown. No media is written to disk or retained for DVR.

The adapter normalizes to **720p/30 H.264, 2.5 Mbps video, stereo AAC 128 kbps**, preserving aspect ratio with black bars. This is software encoding (`libx264`, ultrafast, two threads), including for already-compatible source files. Normalization keeps stream formats consistent across different programs. Silent videos receive silent audio. HDR tonemapping, subtitles, alternate audio selection and surround passthrough are not implemented in the adapter; the native apps retain their existing track controls. Jellyfin may perform further client-specific transcoding.

Tune-in uses the current wall-clock airing, including trim in/out points, hidden filler and loop offsets. Media is processed in at most 30-second slices, or until the next trim/loop/airing boundary. Each slice starts with a keyframe; MPEG-TS continuity counters and timestamps persist across slices. Program changes, empty schedules and off-air periods therefore remain within the same HTTP stream. Preparation time is deducted before encoding to avoid overrunning a boundary. Expect normal encoder/client buffering latency; this is not frame-perfect broadcast switching or a guarantee of inaudible transitions.

Missing media, unavailable playback credentials and temporary API failures produce black video with silent audio, with retries at five-second intervals after a bounded upstream attempt. Deleting a playing channel closes its stream. Experimental live-creator airings use the existing resolver and refresh at most every 30 seconds; actual Twitch/YouTube and live-to-scheduled handoffs require external-service acceptance. Redirecting media requests fail closed, matching PrimeTime's existing credential boundary.

Playback URLs stay in adapter memory. A loopback-only, per-clip capability proxy supports HTTP ranges and rewrites HLS child/key URLs. FFmpeg/ffprobe command lines contain only loopback capability URLs, and subprocess stderr and request logs are suppressed. The adapter never falls back to the admin key. It inherits PrimeTime's current trusted-LAN posture: anyone who can reach port 8091 can view channels. Bind it to the intended LAN, as the Compose overlay does.

## Configuration and operation

| Environment | Meaning |
|---|---|
| `PRIMETIME_URL` | Internal PrimeTime origin; default `http://primetime:8090` |
| `PRIMETIME_PUBLIC_URL` | PrimeTime origin reachable by Jellyfin, used for the guide link; required |
| `LIVETV_PUBLIC_URL` | Adapter origin reachable by Jellyfin; required |
| `LIVETV_PORT` | Listen port, default `8091` |
| `LIVETV_TUNERS` | Concurrent incoming streams, default `1`, range `1..4` |

Origins must be HTTP(S), without embedded credentials, query, fragment or path prefix. The overlay sets both public origins from `PRIMETIME_BIND_IP`. Adjust its environment if Jellyfin needs different addresses. The container healthcheck assumes the default listen port.

PrimeTime's **Watch in Jellyfin** status checks use the internal `PRIMETIME_LIVETV_ADAPTER_URL` on the **PrimeTime server**, which Compose defaults to `http://jellyfin-live-tv:8091`. Set it to the adapter's internal HTTP(S) origin for a separate deployment. The tuner address shown to users comes from the adapter's advertised public origin when available.

To disable, stop just this service (then remove/disable the tuner in Jellyfin):

```sh
docker compose -f docker-compose.yml -f docker-compose.live-tv.yml \
  --profile jellyfin-live-tv stop jellyfin-live-tv
```

The image pins Python `3.13.13-alpine3.22` and Alpine FFmpeg `6.1.2-r2`; record the deployed image digest. Update pins deliberately and rerun the tests below plus real Jellyfin boundary/recovery acceptance. FFmpeg's build includes GPL components (libx264); retain its license/source obligations when redistributing an image. No image is published by these instructions.

## Verification

```sh
python3 -m unittest discover -s Tests/LiveTV -v
```

Run from the repository root with Python 3.10+ and `ffmpeg`/`ffprobe` on PATH. Fixtures cover the server's saved now contract, tune-in/trim/loop/gap rules, tuner discovery and XMLTV-ID mapping, capacity, credential-safe HLS rewrites, redirect refusal, and a real HTTP MPEG-TS stream across generated media/off-air boundaries. The FFmpeg integration test explicitly skips if the binaries are missing; CI installs both.

Local tests do **not** establish Jellyfin acceptance. On the actual installation verify tuner/guide import and mapping, tune-in, program/filler/loop/off-air boundaries, channel edits/renumber/delete, missing-file/token/network recovery, stop/restart and simultaneous viewers. Inspect CPU/RAM beside Jellyfin on the DS220+ before increasing tuner count, then run a multi-day soak. Also check actual audio continuity, relevant source formats, Jellyfin client playback and optional live creators. Keep native-app direct-play acceptance separate.
