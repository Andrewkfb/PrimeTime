#!/bin/sh
# macOS AVFoundation integration probe using generated media; no real library or credentials.
set -eu
cd "$(dirname "$0")/.."
ffmpeg_bin=${FFMPEG_BIN:-/Applications/Jellyfin.app/Contents/MacOS/ffmpeg}
if [ ! -x "$ffmpeg_bin" ]; then
    echo "Set FFMPEG_BIN to an installed ffmpeg executable." >&2
    exit 1
fi
fixture_dir=$(mktemp -d "${TMPDIR:-/tmp}/primetime-tracks.XXXXXX")
trap 'rm -rf "$fixture_dir"' EXIT HUP INT TERM
cat > "$fixture_dir/captions.srt" <<'EOF'
1
00:00:00,000 --> 00:00:07,000
Generated subtitle fixture
EOF
"$ffmpeg_bin" -hide_banner -loglevel error -y \
    -f lavfi -i color=c=black:s=160x90:r=10:d=8 \
    -f lavfi -i sine=frequency=440:duration=8 -f lavfi -i sine=frequency=880:duration=8 \
    -i "$fixture_dir/captions.srt" -map 0:v -map 1:a -map 2:a -map 3:s -map 3:s \
    -c:v libx264 -preset ultrafast -c:a aac -c:s mov_text \
    -metadata:s:a:0 language=eng -metadata:s:a:1 language=fra \
    -metadata:s:s:0 language=eng -metadata:s:s:1 language=eng \
    -disposition:a:0 default -disposition:a:1 0 -disposition:s:0 0 -disposition:s:1 forced \
    -movflags +faststart "$fixture_dir/first.mp4"
"$ffmpeg_bin" -hide_banner -loglevel error -y -i "$fixture_dir/first.mp4" \
    -map 0:v -map 0:a:1 -map 0:a:0 -c copy -disposition:a:0 default -disposition:a:1 0 \
    -movflags +faststart "$fixture_dir/next.mp4"
"$ffmpeg_bin" -hide_banner -loglevel error -y -i "$fixture_dir/first.mp4" \
    -map 0:v -map 0:a:0 -c copy -movflags +faststart "$fixture_dir/plain.mp4"
"$ffmpeg_bin" -hide_banner -loglevel error -y -i "$fixture_dir/first.mp4" \
    -map 0:v -c copy -movflags +faststart "$fixture_dir/silent.mp4"
# Isolate the tiny shared policy module from whichever SwiftPM toolchain last built the server.
xcrun swiftc -parse-as-library -swift-version 6 -emit-object -emit-module -module-name PrimeTimeCore \
    Sources/PrimeTimeCore/Client/MediaLanguage.swift -o "$fixture_dir/MediaLanguage.o" \
    -emit-module-path "$fixture_dir/PrimeTimeCore.swiftmodule"
xcrun swiftc -parse-as-library -swift-version 6 -I "$fixture_dir" \
    Apps/PrimeTimeTV/PrimeTimeTV/Player/PlaybackTracks.swift Tests/PlaybackProbes/AppleTracksProbe.swift \
    "$fixture_dir/MediaLanguage.o" -o "$fixture_dir/apple-tracks-probe"
"$fixture_dir/apple-tracks-probe" "$fixture_dir/first.mp4" "$fixture_dir/next.mp4" "$fixture_dir/plain.mp4" "$fixture_dir/silent.mp4"
