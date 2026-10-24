FROM python:3.13.13-alpine3.22
RUN pip install --no-cache-dir streamlink==8.6.2
WORKDIR /app
COPY resolve.py /app/resolve.py
USER 65532:65532
EXPOSE 8080
CMD ["python", "-B", "/app/resolve.py"]
