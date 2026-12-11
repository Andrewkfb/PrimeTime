# One PrimeTime image for every container in the standard install.
#   primetime         default entrypoint, UID/GID 10001 (unchanged)
#   jellyfin-live-tv  Compose sets the tuner entrypoint and UID/GID 65532, plus GID 10001
# The server is the standard-library Python package from Sources/primetime, run by the
# base image's Python. /usr/local/bin/PrimeTimeServer is a small sh wrapper that execs
# Python, so Python is PID 1 and receives SIGTERM. The package is compiled at build time
# and Python never writes bytecode, so the read-only root filesystem stays untouched.
FROM python:3.13.13-alpine3.22
RUN apk add --no-cache ca-certificates tzdata ffmpeg=6.1.2-r2 \
    && addgroup -g 10001 primetime \
    && adduser -D -u 10001 -G primetime primetime \
    && mkdir /config /run/primetime-tuner \
    && chown primetime:primetime /config /run/primetime-tuner \
    && chmod 0750 /run/primetime-tuner
# .dockerignore admits Sources/primetime without __pycache__ or PORTING.md.
COPY Sources/primetime /usr/local/lib/primetime/server/primetime
RUN python -m compileall -q /usr/local/lib/primetime/server/primetime \
    && printf '%s\n' \
        '#!/bin/sh' \
        'PYTHONPATH=/usr/local/lib/primetime/server' \
        'PYTHONDONTWRITEBYTECODE=1' \
        'export PYTHONPATH PYTHONDONTWRITEBYTECODE' \
        'exec /usr/local/bin/python -B -P -m primetime "$@"' \
        > /usr/local/bin/PrimeTimeServer \
    && chmod 0755 /usr/local/bin/PrimeTimeServer
COPY Public /usr/local/share/primetime/Public
COPY --chmod=644 docker/jellyfin-live-tv/adapter.py /usr/local/lib/primetime/jellyfin-live-tv/adapter.py
USER 10001:10001
ENV PRIMETIME_HOST=0.0.0.0 PRIMETIME_PORT=8090 TZ=America/New_York \
    PRIMETIME_CONFIG_DIR=/config PRIMETIME_PUBLIC_DIR=/usr/local/share/primetime/Public
EXPOSE 8090
VOLUME ["/config"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD wget -q -O /dev/null http://127.0.0.1:8090/health || exit 1
ENTRYPOINT ["/usr/local/bin/PrimeTimeServer"]
