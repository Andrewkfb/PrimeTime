# Jellyfin Live TV adapter

A tuner that makes PrimeTime channels watchable inside Jellyfin's Live TV section, following the [Tunarr setup pattern](https://tunarr.com/configure/clients/jellyfin/). It presents an HTTP HDHomeRun-compatible tuner, an optional M3U playlist, and links to PrimeTime's existing XMLTV guide. No Jellyfin plugin is required.

The adapter reads PrimeTime's lineup and guide and, in the bundled install, the scheduled source over a private socket. It does not own schedules, access the database, edit Jellyfin metadata, or report watched progress, so Live TV sessions leave the source items' watch history unchanged. PrimeTime's native TV apps are not part of this release, and the bundled install withdraws their routes.

## Install

The standard Docker install starts the tuner by default. It runs from the same `ghcr.io/andrewkfb/primetime` image as PrimeTime and the Streamlink resolver, so an install pulls one image and is identified by one tag or digest. Compose runs three containers from it, each with its own entrypoint and user:

| Container | Entrypoint | User |
|---|---|---|
| `primetime` | image default, `/usr/local/bin/PrimeTimeServer` | `10001:10001` (unchanged) |
| `jellyfin-live-tv` | `python -B /usr/local/lib/primetime/jellyfin-live-tv/adapter.py` | `65532:65532`, plus group `10001` for the tuner socket |
| `streamlink` | `python -B /usr/local/lib/primetime/streamlink/resolve.py` | `65533:65533` |

All three keep read-only root filesystems, no capabilities and `no-new-privileges`. The tuner and Streamlink containers mount an empty, unwritable tmpfs at `/config` and never see PrimeTime's config directory. **Do not give the tuner `JELLYFIN_API_KEY` or another admin credential**; Compose passes provider credentials only to `primetime`.

### Private tuner socket

PrimeTime and the tuner share a private named volume, `primetime-tuner`, at `/run/primetime-tuner`. Both containers get `PRIMETIME_TUNER_SOCKET=/run/primetime-tuner/source.sock`.

- The image creates `/run/primetime-tuner` owned by `10001:10001`, mode `0750`. Docker copies that ownership into the volume when PrimeTime first mounts it.
- PrimeTime mounts the volume read-write and creates the socket with mode `0660`.
- The tuner mounts it read-only (`nocopy`) and reaches the socket through its supplementary group `10001`.
- No other container mounts the volume, and the socket is never published on a host port.

### GHCR tester install or upgrade

Use the release copy of `docker-compose.ghcr.yml` in your install directory. It needs only Docker Compose and the published image. Set `PRIMETIME_BIND_IP` to the host's LAN IP and `PRIMETIME_CONFIG_DIR` to the absolute path of the persistent config directory, writable by UID/GID 10001. In `.env`, set `PRIMETIME_TAG` to a released `sha-<seven-character-commit>` tag. The default is `latest`. Pin a tag for any test that must be reproducible, and record the image digest.

```sh
docker compose -f docker-compose.ghcr.yml config --quiet
docker compose -f docker-compose.ghcr.yml pull
docker compose -f docker-compose.ghcr.yml up -d
```

The older `--profile jellyfin-live-tv` flag is still accepted and changes nothing. Only images built from this change contain the tuner. `latest` and earlier `sha-` tags published before it do not, so this Compose file cannot start them; see [Return to an earlier build](#return-to-an-earlier-build).

For an upgrade, keep the same install directory, Compose project name, persistent config, private `.env` and LAN IP. Stop PrimeTime and back up its config directory first, and record the old and new tags and digests. Replace the Compose file, update `PRIMETIME_TAG` and run the same commands. The tuner keeps port **8091**, its service name and the advertised `http://PRIMETIME_BIND_IP:8091` address, so its HDHomeRun `DeviceID`, channel URLs and XMLTV IDs stay the same.

To stop only the tuner, run `docker compose -f docker-compose.ghcr.yml stop jellyfin-live-tv`, then disable its tuner in Jellyfin. `up -d` starts it again.

### Return to an earlier build

Builds released before the single image used three packages (`primetime`, `primetime-streamlink`, `primetime-jellyfin-live-tv`) and a Compose file that starts the tuner only under `--profile jellyfin-live-tv`. Their tags are unchanged. To go back to one:

1. Stop the stack: `docker compose -f docker-compose.ghcr.yml down`. This keeps the config directory and the `primetime-tuner` volume.
2. Restore the config backup taken before the upgrade. A newer server may have changed the database, so do not run an older server on the upgraded config.
3. Replace `docker-compose.ghcr.yml` with the copy from that build's commit, for example `git show 445e15e:docker/docker-compose.ghcr.yml`, and set `PRIMETIME_TAG=sha-445e15e`.
4. Run `docker compose -f docker-compose.ghcr.yml --profile jellyfin-live-tv pull` and then `up -d`. The old tuner image is in the `primetime-jellyfin-live-tv` package and requires read access to that package.

The old Compose file does not use the `primetime-tuner` volume. Remove it with `docker volume rm <project>_primetime-tuner` if you do not return to the newer build. To return to the newer build, restore its Compose file and tag.

### Local source build

Build the static server (`Scripts/build-linux.sh`) and then the image from the repository root:

```sh
docker build --platform linux/amd64 -f docker/Dockerfile -t primetime:local .
```

From the `docker` directory, with the normal private Compose environment loaded and `PRIMETIME_IMAGE=primetime:local`:

```sh
docker compose -f docker-compose.yml up -d
```

`docker-compose.yml` matches the release file except that it reads `PRIMETIME_IMAGE` instead of pulling from GHCR. The older `-f docker-compose.yml -f docker-compose.live-tv.yml --profile jellyfin-live-tv` command still works; the overlay adds nothing. The tuner publishes port **8091** on `PRIMETIME_BIND_IP`. Jellyfin must reach both that LAN address and PrimeTime on port **8090**.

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

Playback URLs stay in adapter memory. A loopback-only, per-clip capability proxy supports HTTP ranges and rewrites HLS child/key URLs. FFmpeg/ffprobe command lines contain only loopback capability URLs, and subprocess stderr and request logs are suppressed. The adapter never falls back to the admin key. It inherits PrimeTime's current trusted-LAN posture: anyone who can reach port 8091 can view channels. Bind it to the intended LAN, as the standard Compose files do.

## Configuration and operation

| Environment | Meaning |
|---|---|
| `PRIMETIME_URL` | Internal PrimeTime origin; default `http://primetime:8090` |
| `PRIMETIME_PUBLIC_URL` | PrimeTime origin reachable by Jellyfin, used for the guide link; required |
| `LIVETV_PUBLIC_URL` | Adapter origin reachable by Jellyfin; required |
| `LIVETV_PORT` | Listen port, default `8091` |
| `LIVETV_TUNERS` | Concurrent incoming streams, default `1`, range `1..4` |
| `PRIMETIME_TUNER_SOCKET` | Private source socket shared with PrimeTime; Compose sets `/run/primetime-tuner/source.sock` |

Origins must be HTTP(S), without embedded credentials, query, fragment or path prefix. Compose sets both public origins from `PRIMETIME_BIND_IP`. Adjust them if Jellyfin needs different addresses. Changing `LIVETV_PUBLIC_URL` changes the tuner's `DeviceID`, so Jellyfin may treat it as a new tuner. The Compose healthcheck assumes the default listen port.

PrimeTime's **Watch in Jellyfin** status checks use the internal `PRIMETIME_LIVETV_ADAPTER_URL` on the **PrimeTime server**, which Compose defaults to `http://jellyfin-live-tv:8091`. Set it to the tuner's internal HTTP(S) origin for a separate deployment. The tuner address shown to users comes from the tuner's advertised public origin when available.

The image is based on Python `3.13.13-alpine3.22` with Alpine FFmpeg `6.1.2-r2` and Streamlink `8.6.2`, the same pins as the former separate tuner and Streamlink images. It is built for `linux/amd64` only. The PrimeTime server is a static binary and does not depend on the base image. Record the deployed image digest. Update pins deliberately and rerun the tests below plus real Jellyfin boundary/recovery acceptance. FFmpeg's build includes GPL components (libx264); retain its license/source obligations when redistributing the image. These instructions publish nothing.

## Verification

```sh
python3 -m unittest discover -s Tests/LiveTV -v
```

Run from the repository root with Python 3.10+ and `ffmpeg`/`ffprobe` on PATH. Fixtures cover the server's saved now contract, tune-in/trim/loop/gap rules, tuner discovery and XMLTV-ID mapping, capacity, credential-safe HLS rewrites, redirect refusal, and a real HTTP MPEG-TS stream across generated media/off-air boundaries. The FFmpeg integration test explicitly skips if the binaries are missing; CI installs both.

Local tests do **not** establish Jellyfin acceptance. On the actual installation verify tuner/guide import and mapping, tune-in, program/filler/loop/off-air boundaries, channel edits/renumber/delete, missing-file/token/network recovery, stop/restart and simultaneous viewers. Inspect CPU/RAM beside Jellyfin on the DS220+ before increasing tuner count, then run a multi-day soak. Also check actual audio continuity, relevant source formats, Jellyfin client playback and optional live creators. Keep native-app direct-play acceptance separate.
