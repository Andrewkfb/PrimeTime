FROM alpine:3.23
RUN apk add --no-cache ca-certificates tzdata \
    && addgroup -g 10001 primetime \
    && adduser -D -u 10001 -G primetime primetime \
    && mkdir /config && chown primetime:primetime /config
COPY --chmod=755 dist/PrimeTimeServer /usr/local/bin/PrimeTimeServer
COPY Public /usr/local/share/primetime/Public
USER 10001:10001
ENV PRIMETIME_HOST=0.0.0.0 PRIMETIME_PORT=8090 TZ=America/New_York \
    PRIMETIME_CONFIG_DIR=/config PRIMETIME_PUBLIC_DIR=/usr/local/share/primetime/Public
EXPOSE 8090
VOLUME ["/config"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD wget -q -O /dev/null http://127.0.0.1:8090/health || exit 1
ENTRYPOINT ["/usr/local/bin/PrimeTimeServer"]
