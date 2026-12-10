#!/bin/sh
# Builds and runs the server for local development, loading dev-config/server.env if present.
# The database goes to ./data (ignored by Git); the webhook secret defaults to a dev-only value.
set -eu
cd "$(dirname "$0")/.."
if [ -f dev-config/server.env ]; then
    set -a
    . ./dev-config/server.env
    set +a
fi
export PRIMETIME_CONFIG_DIR="${PRIMETIME_CONFIG_DIR:-data}"
if [ -z "${PRIMETIME_TUNER_SOCKET:-}" ]; then
    mkdir -p "$PRIMETIME_CONFIG_DIR"
    export PRIMETIME_TUNER_SOCKET="$(cd "$PRIMETIME_CONFIG_DIR" && pwd)/source.sock"
fi
mkdir -p "$(dirname "$PRIMETIME_TUNER_SOCKET")"
export PRIMETIME_WEBHOOK_SECRET="${PRIMETIME_WEBHOOK_SECRET:-dev-hook-secret}"
"${SWIFT_BIN:-swift}" build --product PrimeTimeServer
exec .build/debug/PrimeTimeServer
