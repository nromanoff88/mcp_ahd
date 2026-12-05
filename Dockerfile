ARG BASE_IMAGE=python:3.12-slim

FROM ${BASE_IMAGE} AS builder

USER root

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY pyproject.toml DESIGN.md ./
COPY src ./src

RUN python -m venv /opt/ahd-venv && \
    env -u PIP_USER /opt/ahd-venv/bin/pip install --no-cache-dir .

FROM ${BASE_IMAGE} AS runtime

USER root

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/ahd-venv/bin:$PATH" \
    AHD_TRANSPORT=streamable-http \
    AHD_HOST=0.0.0.0 \
    AHD_PORT=8000 \
    AHD_SCHEMA_DOCS_PATH=/app/tables/meta_schema_tables.md

RUN (groupadd --system app || true) && \
    (id -u app >/dev/null 2>&1 || useradd --system --gid app --home-dir /app app)

WORKDIR /app

COPY --from=builder /opt/ahd-venv /opt/ahd-venv
COPY tables/meta_schema_tables.md ./tables/meta_schema_tables.md

RUN chown -R app:app /app

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD /opt/ahd-venv/bin/python -c "import socket; s = socket.create_connection(('127.0.0.1', 8000), timeout=3); s.close()"

ENTRYPOINT []
CMD ["ahd-mcp"]
