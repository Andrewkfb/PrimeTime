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
export PRIMETIME_WEBHOOK_SECRET="${PRIMETIME_WEBHOOK_SECRET:-dev-hook-secret}"
"${SWIFT_BIN:-swift}" build --product PrimeTimeServer
exec .build/debug/PrimeTimeServer
