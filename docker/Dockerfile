# One PrimeTime image for every container in the standard install.
#   primetime         default entrypoint, UID/GID 10001 (unchanged)
#   jellyfin-live-tv  Compose sets the tuner entrypoint and UID/GID 65532, plus GID 10001
#   streamlink        Compose sets the resolver entrypoint and UID/GID 65533
# The base and pins match the former separate tuner and Streamlink images:
# Python 3.13.13 on Alpine 3.22, FFmpeg 6.1.2-r2, Streamlink 8.6.2.
# The server is a static linux/amd64 binary and needs nothing from the base image.
FROM python:3.13.13-alpine3.22
RUN apk add --no-cache ca-certificates tzdata ffmpeg=6.1.2-r2 \
    && pip install --no-cache-dir streamlink==8.6.2 \
    && addgroup -g 10001 primetime \
    && adduser -D -u 10001 -G primetime primetime \
    && mkdir /config /run/primetime-tuner \
    && chown primetime:primetime /config /run/primetime-tuner \
    && chmod 0750 /run/primetime-tuner
COPY --chmod=755 dist/PrimeTimeServer /usr/local/bin/PrimeTimeServer
COPY Public /usr/local/share/primetime/Public
COPY --chmod=644 docker/jellyfin-live-tv/adapter.py /usr/local/lib/primetime/jellyfin-live-tv/adapter.py
COPY --chmod=644 docker/streamlink/resolve.py /usr/local/lib/primetime/streamlink/resolve.py
USER 10001:10001
ENV PRIMETIME_HOST=0.0.0.0 PRIMETIME_PORT=8090 TZ=America/New_York \
    PRIMETIME_CONFIG_DIR=/config PRIMETIME_PUBLIC_DIR=/usr/local/share/primetime/Public
EXPOSE 8090
VOLUME ["/config"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD wget -q -O /dev/null http://127.0.0.1:8090/health || exit 1
ENTRYPOINT ["/usr/local/bin/PrimeTimeServer"]
