#!/bin/sh
# Actual app player + generated media, with an in-memory guide and no configured server/library.
set -eu
cd "$(dirname "$0")/.."
ffmpeg_bin=${FFMPEG_BIN:-/Applications/Jellyfin.app/Contents/MacOS/ffmpeg}
if [ ! -x "$ffmpeg_bin" ]; then echo "Set FFMPEG_BIN to an installed ffmpeg executable." >&2; exit 1; fi
fixture_dir=$(mktemp -d "${TMPDIR:-/tmp}/primetime-recovery.XXXXXX")
trap 'rm -rf "$fixture_dir"' EXIT HUP INT TERM
"$ffmpeg_bin" -hide_banner -loglevel error -y -f lavfi -i color=c=black:s=160x90:r=10:d=30 \
    -f lavfi -i sine=frequency=440:duration=30 -c:v libx264 -preset ultrafast -c:a aac -movflags +faststart "$fixture_dir/media.mp4"
xcrun swiftc -parse-as-library -swift-version 6 -emit-library -emit-module -module-name PrimeTimeCore \
    Sources/PrimeTimeCore/*.swift Sources/PrimeTimeCore/Client/*.swift \
    -o "$fixture_dir/libPrimeTimeCore.dylib" -emit-module-path "$fixture_dir/PrimeTimeCore.swiftmodule"
xcrun swiftc -parse-as-library -swift-version 6 -I "$fixture_dir" -L "$fixture_dir" -lPrimeTimeCore \
    -Xlinker -rpath -Xlinker "$fixture_dir" Apps/PrimeTimeTV/PrimeTimeTV/Player/PlaybackTracks.swift \
    Apps/PrimeTimeTV/PrimeTimeTV/Player/LivePlayer.swift Apps/PrimeTimeTV/PrimeTimeTV/Library/OnDemandModel.swift \
    Tests/PlaybackProbes/LiveRecoveryProbe.swift -o "$fixture_dir/probe"
"$fixture_dir/probe" "$fixture_dir/media.mp4"
