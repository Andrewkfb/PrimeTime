#!/bin/sh
# Runs the local checks CI runs: Python server tests, HTTP smoke, admin UI tests and tuner tests.
# Needs Python 3.13, Node 22 and FFmpeg. Tests that read the private NAS database copy skip when it is absent.
set -eu
cd "$(dirname "$0")/.."
PYTHONPATH=Sources python3 -m unittest discover -s Tests/Python -t Tests/Python
PRIMETIME_BINARY="$PWD/Scripts/primetime-server" python3 Scripts/smoke-test.py
for file in Public/src/*.js; do node --input-type=module --check < "$file"; done
node --test Tests/Admin/*.test.mjs
python3 -m unittest discover -s Tests/LiveTV
