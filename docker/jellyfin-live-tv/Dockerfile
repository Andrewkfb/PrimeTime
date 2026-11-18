FROM python:3.13.13-alpine3.22
RUN apk add --no-cache ffmpeg=6.1.2-r2
WORKDIR /app
COPY adapter.py /app/adapter.py
USER 65532:65532
EXPOSE 8091
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/health', timeout=3).read()"
CMD ["python", "-B", "/app/adapter.py"]
