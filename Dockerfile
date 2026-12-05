FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY pyproject.toml DESIGN.md ./
COPY src ./src

RUN pip install --upgrade pip && \
    pip install --prefix=/install .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AHD_TRANSPORT=streamable-http \
    AHD_HOST=0.0.0.0 \
    AHD_PORT=8000 \
    AHD_SCHEMA_DOCS_PATH=/app/tables/meta_schema_tables.md

RUN groupadd --system app && useradd --system --gid app --home-dir /app app

WORKDIR /app

COPY --from=builder /install /usr/local
COPY tables/meta_schema_tables.md ./tables/meta_schema_tables.md

RUN chown -R app:app /app

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import socket; s = socket.create_connection(('127.0.0.1', 8000), timeout=3); s.close()"

CMD ["ahd-mcp"]
