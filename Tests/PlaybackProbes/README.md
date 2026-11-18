# Manual Apple integration probes

Run from the repository root. These scripts compile temporary probes and use generated/local test media, without real library credentials:

- `Scripts/check-live-recovery.sh`: actual app `LivePlayer` delayed handoffs, failed/empty queues and recovery.
- `Scripts/check-apple-tracks.sh`: AVFoundation audio/subtitle selection, persistence and missing-track fallback.
- `Scripts/check-apple-discovery.sh`: native Bonjour discovery and endpoint parsing.

They require the Apple toolchain; media scripts use an installed ffmpeg (`FFMPEG_BIN` overrides the Jellyfin-bundled default). Passing on macOS does not establish physical Apple TV behavior, NAS reachability or external-network acceptance.
