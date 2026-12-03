# syntax=docker/dockerfile:1
# PRELIMINARY PROXY benchmark image (experiment/standalone-benchmark). Never tagged yapchain:local.
# Targets: "stack" (PostgreSQL + API + worker + Caddy + the built demo/, measured under one cgroup) and
# "loadgen" (Python asyncio load generator + invariant checker, runs OUTSIDE the limited cgroup).
# Build context: the repository root (see compose.yaml).

# --- build tools (never part of the measured budget) -------------------------------------------------------------------
FROM node:22-bookworm-slim AS web
WORKDIR /w
COPY demo/package.json demo/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY demo/ ./
RUN npm run build

FROM python:3.14-slim-trixie AS pybuild
RUN pip install --no-cache-dir uv==0.13.7
WORKDIR /app
COPY backend/ /app/backend/
COPY libs/ /app/libs/
RUN cd backend && UV_PYTHON=/usr/local/bin/python3.14 UV_PROJECT_ENVIRONMENT=/app/venv uv sync --locked --no-dev \
 && uv pip install --python /app/venv/bin/python "aiohttp>=3.12,<4" \
 && /app/venv/bin/python -c "import aiohttp; print('aiohttp', aiohttp.__version__)"

FROM caddy:2-alpine AS caddy

# --- the measured stack: the same Debian release as the official postgres image ------------------------------------------
FROM postgres:18.1 AS stack
COPY --from=python:3.14-slim-trixie /usr/local /usr/local
COPY --from=caddy /usr/bin/caddy /usr/bin/caddy
COPY --from=pybuild /app /app
COPY --from=web /w/dist /srv/web
COPY tools/benchmark/stack/ /app/bench/
RUN apt-get update && apt-get install -y --no-install-recommends libffi8 libbz2-1.0 liblzma5 && rm -rf /var/lib/apt/lists/* \
 && ldconfig \
 && groupadd --gid 10001 yapbet && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin yapbet \
 && mkdir -p /state /outbox /pgdata \
 && /app/venv/bin/python -c "import psycopg, yapbet, uvicorn; print('python ok')"
ENV PATH=/app/venv/bin:/usr/lib/postgresql/18/bin:$PATH \
    PGDATA=/pgdata/data
ENTRYPOINT ["/app/venv/bin/python", "/app/bench/supervisor.py"]
CMD ["run"]

# --- the load generator (outside the budget) -----------------------------------------------------------------------------
FROM python:3.14-slim-trixie AS loadgen
COPY --from=pybuild /app /app
COPY tools/benchmark/loadgen/ /app/bench/
COPY --from=web /w/dist/index.html /app/bench/index.html
ENV PATH=/app/venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /app/bench
ENTRYPOINT ["/app/venv/bin/python", "/app/bench/loadgen.py"]
