#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
probe_dir=$(mktemp -d "${TMPDIR:-/tmp}/primetime-discovery.XXXXXX")
trap 'rm -rf "$probe_dir"' EXIT
xcrun swiftc -swift-version 6 -parse-as-library \
  Apps/PrimeTimeTV/PrimeTimeTV/Support/ServerDiscovery.swift \
  Tests/PlaybackProbes/DiscoveryProbe.swift -o "$probe_dir/probe"
"$probe_dir/probe"
