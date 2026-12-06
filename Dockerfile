# syntax=docker/dockerfile:1
# Multi-stage build: compile/install in a "builder" stage, ship only what runs.
# Result: smaller image, fewer CVEs, no build tools in production.

FROM python:3.13-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml README.md ./
COPY app ./app
RUN python -m venv /opt/venv && /opt/venv/bin/pip install ".[all]"

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8080 \
    DB_PATH=/tmp/resolve.db
# Never run as root in a container.
# /data is where a mounted volume holds the database (docker-compose.yml). It must exist in the
# image and belong to appuser: otherwise Docker creates it owned by root and the app can't write.
RUN useradd --create-home --uid 10001 appuser && mkdir -p /data && chown appuser /data
WORKDIR /srv
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY static ./static
USER appuser
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://localhost:{os.environ[\"PORT\"]}/healthz')"
# Cloud Run injects $PORT; shell form so it expands.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --no-access-log
