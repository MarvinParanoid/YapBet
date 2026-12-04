# syntax=docker/dockerfile:1
# Production application image (API, worker, migrate, admin): one image, different commands.
# Built from the repository root:  docker build -f deploy/Dockerfile -t yapbet-app:local .
# Bases are pinned by digest (D126 / OPS-1). The dev dependency group is NOT installed (uv sync --no-dev).
# Idea and layout adapted from tools/benchmark/Dockerfile of the unmerged branch experiment/standalone-benchmark.
ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

FROM ${PYTHON_IMAGE} AS build
RUN pip install --no-cache-dir uv==0.13.7
WORKDIR /app
COPY backend/ /app/backend/
COPY libs/ /app/libs/
WORKDIR /app/backend
RUN UV_PYTHON=/usr/local/bin/python3.14 UV_PROJECT_ENVIRONMENT=/app/venv uv sync --locked --no-dev \
 && find /app -name '__pycache__' -prune -exec rm -rf {} + \
 && rm -rf /app/backend/tests

FROM ${PYTHON_IMAGE} AS runtime
ARG SERVICE_VERSION=dev
RUN groupadd --gid 10001 yapbet \
 && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin yapbet
COPY --from=build /app /app
COPY deploy/scripts/healthcheck.py deploy/scripts/verify_audit.py /app/deploy/
ENV PATH=/app/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MALLOC_ARENA_MAX=2 \
    YAPBET_SERVICE_VERSION=${SERVICE_VERSION}
WORKDIR /app/backend
USER 10001:10001
# yapbet-api | yapbet-worker | yapbet-migrate | yapbet-admin
CMD ["yapbet-api"]
