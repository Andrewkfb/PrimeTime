FROM python:3-alpine
RUN pip install --no-cache-dir streamlink
WORKDIR /app
COPY resolve.py /app/resolve.py
USER 65532:65532
EXPOSE 8080
CMD ["python", "-B", "/app/resolve.py"]
