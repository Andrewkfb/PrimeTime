#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
: "${SWIFT_BIN:=swift}"
"$SWIFT_BIN" build --swift-sdk x86_64-swift-linux-musl -c release --product PrimeTimeServer -j 2
binary="$("$SWIFT_BIN" build --swift-sdk x86_64-swift-linux-musl -c release --show-bin-path)/PrimeTimeServer"
file "$binary" | grep -q 'ELF 64-bit.*x86-64.*statically linked' || {
    echo 'Expected a statically linked Linux amd64 executable.' >&2
    exit 1
}
mkdir -p dist
cp "$binary" dist/PrimeTimeServer
