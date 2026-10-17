#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -z "${SWIFT_BIN:-}" ] && [ "$(xcode-select -p 2>/dev/null || true)" = /Library/Developer/CommandLineTools ]; then
    developer=/Library/Developer/CommandLineTools/Library/Developer
    swift test -j 2 \
        -Xswiftc -F -Xswiftc "$developer/Frameworks" \
        -Xlinker -rpath -Xlinker "$developer/Frameworks" \
        -Xlinker -rpath -Xlinker "$developer/usr/lib"
else
    "${SWIFT_BIN:-swift}" test -j 2
fi
