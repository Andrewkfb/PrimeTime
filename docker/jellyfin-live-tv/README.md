# Jellyfin Live TV adapter

A tuner that makes PrimeTime channels watchable inside Jellyfin's Live TV section, following the [Tunarr setup pattern](https://tunarr.com/configure/clients/jellyfin/). It presents an HTTP HDHomeRun-compatible tuner, an optional M3U playlist, and links to PrimeTime's existing XMLTV guide. No Jellyfin plugin is required.

The adapter reads PrimeTime's lineup and guide and gets scheduled media over a private Unix socket. PrimeTime owns the schedule and talks to Jellyfin with a single server-side API key. Tuning a channel leaves the source item's watch history unchanged.

## Install

Docker Compose starts PrimeTime and the tuner from the same `ghcr.io/andrewkfb/primetime` image. Each service has its own entrypoint and user.

| Container | Entrypoint | User |
|---|---|---|
| `primetime` | image default, `/usr/local/bin/PrimeTimeServer` | `10001:10001` (unchanged) |
| `jellyfin-live-tv` | `python -B /usr/local/lib/primetime/jellyfin-live-tv/adapter.py` | `65532:65532`, plus group `10001` for the tuner socket |

Both services use read-only root filesystems, drop capabilities and set `no-new-privileges`. The tuner mounts an empty, unwritable tmpfs at `/config`. Only `primetime` receives Jellyfin credentials and mounts the persistent config directory.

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

For an upgrade, save the existing Compose file and record the old and new tags and digests. Run `docker compose down` with the previous Compose file and the options used to start the previous stack, then back up its persistent config directory. Keep the same Compose project name, config directory and LAN IP. Replace the Compose file, update `PRIMETIME_TAG` and run the install commands above.

The tuner keeps port **8091** and the advertised `http://PRIMETIME_BIND_IP:8091` origin. Its HDHomeRun device ID, stream URLs and XMLTV IDs carry over. Saved creator channels become scheduled channels with their existing fallback programming, numbers, logos and groups.

PrimeTime loads saved Jellyfin connections from the existing config directory. An old saved user ID supplies the personal-data account when the file has no explicit selection. For environment-managed installs, use `JELLYFIN_PERSONAL_USER_ID` for the account whose favorites and watch history you want. The Compose files also accept the previous `JELLYFIN_USER_ID` value from `.env` as an upgrade fallback.

To stop only the tuner, run `docker compose -f docker-compose.ghcr.yml stop jellyfin-live-tv`, then disable its tuner in Jellyfin. `up -d` starts it again.

### Upgrading from a standalone container

1. Record the existing image tag, port binding, config mount and private environment settings.
2. Stop the standalone container. Make a private copy of the **entire** host directory mounted at `/config`, preserving file ownership and permissions. This includes `credentials.json` on installs set up in the browser. A downloaded PrimeTime backup excludes that file.
3. Set `PRIMETIME_CONFIG_DIR` to the original directory and `PRIMETIME_BIND_IP` to the host's LAN IP. Keep the saved Jellyfin connection or supply the same `JELLYFIN_URL`, `JELLYFIN_API_KEY` and previous `JELLYFIN_USER_ID` in the private Compose environment. Compose uses that user ID as the default personal-data account. Remove the obsolete playback-token setting.
4. Pin `PRIMETIME_TAG=sha-7221078` and run the GHCR install commands above. That release migrates the database in place; later images refuse an older schema and name that tag. Confirm the existing lineup, then add the HDHomeRun tuner and XMLTV guide to Jellyfin if this is the first tuner install.
5. Pin the new tag and run the install commands again. `sha-7221078` and the current images use the same database schema (12).

### Rollback

1. Run `docker compose -f docker-compose.ghcr.yml down` to stop both services.
2. Move the upgraded config directory aside. Restore the entire pre-upgrade copy at the original path with its ownership and permissions. The previous image refuses the newer database schema.
3. Start the previous standalone container with its original tag, config mount, port binding and private environment settings. For an earlier Compose install, restore its Compose file and use its pinned tag. Confirm the Jellyfin connection and lineup, then disable the new tuner and guide in Jellyfin if you added them during the upgrade.

From the current image back to `sha-7221078` or another schema-12 release, the database needs no restore. To roll back, run `docker compose down`, set `PRIMETIME_TAG` to the previous tag and run `up -d` on the same config directory. The Linux upgrade check switches a `sha-7221078` install to the new image and back this way.

### Local source build

Build the image from the repository root. It copies the Python server from `Sources/primetime`:

```sh
docker build --platform linux/amd64 -f docker/Dockerfile -t primetime:local .
```

From the `docker` directory, with the normal private Compose environment loaded and `PRIMETIME_IMAGE=primetime:local`:

```sh
docker compose -f docker-compose.yml up -d
```

`docker-compose.yml` matches the release file except that it reads `PRIMETIME_IMAGE` instead of pulling from GHCR. The tuner publishes port **8091** on `PRIMETIME_BIND_IP`. Jellyfin must reach both that LAN address and PrimeTime on port **8090**.

## Add to Jellyfin

In PrimeTime, **Channels → Watch in Jellyfin** opens these steps after you save a channel. Its status check shows tuner reachability, capacity, the channel count and whether the tuner can read a scheduled source. Confirm tuner import, guide mapping and actual playback in Jellyfin.

1. Open **Dashboard → Live TV → Tuner Devices → Add**.
2. Choose **HDHomeRun** and enter `http://NAS-LAN-IP:8091` manually. UDP/SSDP auto-detection is not implemented; using the address is the supported setup path. Leave hardware-transcoding options off. The tuner software encodes the stream.
3. Under **TV Guide Data Providers**, add **XMLTV** with `http://NAS-LAN-IP:8090/api/guide.xml?days=7` as the file/URL.
4. Apply that guide to the PrimeTime tuner. With multiple tuners, avoid assigning overlapping guides to every tuner. Save, refresh guide data, and check channel mappings. XMLTV IDs are `primetime.<channel database ID>` and remain stable when a channel is renumbered. HDHomeRun imports channel numbers/names; if Jellyfin does not match automatically, use **Map Channels** to pair them with the corresponding XMLTV entries.
5. Open **Home → Live TV** in Jellyfin. Confirm channel names/numbers and program listings, then tune a channel and let it cross a program boundary.

Alternatively choose an **M3U Tuner** and use `http://NAS-LAN-IP:8091/channels.m3u`, with the same XMLTV URL. Its `tvg-id` values explicitly match the XMLTV IDs. HDHomeRun is the preferred first acceptance path: Tunarr documents program-boundary stability issues with Jellyfin's M3U path when Jellyfin neither remuxes nor transcodes the stream.

The advertised addresses are configured, not inferred from request headers. `/discover.json`, `/lineup.json`, `/lineup_status.json`, `/channels.m3u` and `/health` are read-only. `/` returns the setup addresses. Discovery, lineup and playlist contain no media credentials. Channel URLs are `/stream/<channel database ID>.ts`.

## Playback and resource use

Only an active tuner request runs FFmpeg. Each request uses one tuner slot and one encoder, default **one slot**; `LIVETV_TUNERS=1..4` changes the cap after restart. Jellyfin may share a tuner stream between its viewers; separate incoming requests consume separate slots. Excess requests get HTTP 503. Slots and subprocesses are released on disconnect, failure and shutdown. No media is written to disk or retained for DVR.

The adapter normalizes to **720p/30 H.264, 2.5 Mbps video, stereo AAC 128 kbps**, preserving aspect ratio with black bars. This is software encoding (`libx264`, ultrafast, two threads), including for already-compatible source files. Normalization keeps stream formats consistent across different programs. Silent videos receive silent audio. HDR tonemapping, subtitles, alternate audio selection and surround passthrough are not implemented in the adapter. Jellyfin may perform further client-specific transcoding.

Tune-in uses the current wall-clock airing, including trim in/out points, hidden filler and loop offsets. Media is processed in at most 30-second slices, or until the next trim/loop/airing boundary. Each slice starts with a keyframe; MPEG-TS continuity counters and timestamps persist across slices. Program changes, empty schedules and off-air periods therefore remain within the same HTTP stream. Preparation time is deducted before encoding to avoid overrunning a boundary. Expect normal encoder/client buffering latency; this is not frame-perfect broadcast switching or a guarantee of inaudible transitions.

Missing media and temporary upstream failures produce black video with silent audio, with retries after each short slate. Deleting a playing channel closes its stream.

A loopback-only proxy gives FFmpeg and ffprobe per-clip HTTP URLs. It passes byte ranges over the Unix socket and removes each URL when the clip ends. PrimeTime sends the Jellyfin API key upstream and refuses redirects. Anyone who can reach port 8091 can view channels, so bind it to the intended LAN.

## Configuration and operation

| Environment | Meaning |
|---|---|
| `PRIMETIME_URL` | Internal PrimeTime origin; default `http://primetime:8090` |
| `PRIMETIME_PUBLIC_URL` | PrimeTime origin reachable by Jellyfin, used for the guide link; required |
| `LIVETV_PUBLIC_URL` | Adapter origin reachable by Jellyfin; required |
| `LIVETV_PORT` | Listen port, default `8091` |
| `LIVETV_TUNERS` | Concurrent incoming streams, default `1`, range `1..4` |
| `PRIMETIME_TUNER_SOCKET` | Private source socket shared with PrimeTime, default `/run/primetime-tuner/source.sock` |

Origins must be HTTP(S), without embedded credentials, query, fragment or path prefix. Compose sets both public origins from `PRIMETIME_BIND_IP`. Adjust them if Jellyfin needs different addresses. Changing `LIVETV_PUBLIC_URL` changes the tuner's `DeviceID`, so Jellyfin may treat it as a new tuner. The Compose healthcheck assumes the default listen port.

PrimeTime's **Watch in Jellyfin** status checks use the internal `PRIMETIME_LIVETV_ADAPTER_URL` on the **PrimeTime server**, which Compose defaults to `http://jellyfin-live-tv:8091`. The tuner address shown to users comes from the tuner's advertised public origin when available.

The image is based on Python `3.13.13-alpine3.22` with Alpine FFmpeg `6.1.2-r2`. It is built for `linux/amd64` only. The PrimeTime server is the standard-library Python package from `Sources/primetime`, run by the image's Python through the `/usr/local/bin/PrimeTimeServer` wrapper. Record the deployed image digest. Update pins deliberately and rerun the tests below plus real Jellyfin boundary/recovery acceptance. FFmpeg's build includes GPL components (libx264); retain its license/source obligations when redistributing the image. These instructions publish nothing.

## Verification

```sh
python3 -m unittest discover -s Tests/LiveTV -v
```

Run from the repository root with Python 3.10+ and `ffmpeg`/`ffprobe` on PATH. Fixtures cover the server's saved now contract, tune-in/trim/loop/gap rules, tuner discovery and XMLTV-ID mapping, capacity, private source paths, redirect refusal, and MPEG-TS playback across generated media and off-air boundaries. The FFmpeg integration test explicitly skips if the binaries are missing; CI installs both.

Local tests do **not** establish Jellyfin acceptance. On the actual installation verify tuner/guide import and mapping, tune-in, program/filler/loop/off-air boundaries, channel edits/renumber/delete, missing-file, credential and network recovery, stop/restart and simultaneous viewers. Inspect CPU/RAM beside Jellyfin on the DS220+ before increasing tuner count, then run a multi-day soak. Also check actual audio continuity, relevant source formats and Jellyfin client playback.
