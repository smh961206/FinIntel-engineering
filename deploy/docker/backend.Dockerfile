ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.27@sha256:143b40f4ab56a780f43377604702107b5a35f83a4453daf1e4be691358718a6a
ARG PYTHON_IMAGE=python:3.12.12-slim-trixie@sha256:f3fa41d74a768c2fce8016b98c191ae8c1bacd8f1152870a3f9f87d350920b7c
ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0
FROM ${UV_IMAGE} AS uv-bin
FROM ${PYTHON_IMAGE} AS runtime
COPY --from=uv-bin /uv /uvx /usr/local/bin/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv PATH=/app/.venv/bin:$PATH HOME=/home/finintel
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates ffmpeg postgresql-client-17 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 finintel && useradd -u 10001 -g 10001 -m finintel
WORKDIR /app
COPY backend/pyproject.toml backend/README.md backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --locked --no-dev
COPY config/ /app/config/
COPY prompts/ /app/prompts/
COPY schemas/ /app/schemas/
COPY openapi.yaml /app/openapi.yaml
USER 10001:10001
FROM ${PLAYWRIGHT_IMAGE} AS collector
COPY --from=uv-bin /uv /uvx /usr/local/bin/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv PATH=/app/.venv/bin:$PATH HOME=/home/finintel PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 finintel && useradd -u 10001 -g 10001 -m finintel
WORKDIR /app
COPY backend/pyproject.toml backend/README.md backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra browser
COPY backend/ ./
RUN uv sync --locked --no-dev --extra browser
COPY config/ /app/config/
COPY prompts/ /app/prompts/
COPY schemas/ /app/schemas/
COPY openapi.yaml /app/openapi.yaml
USER 10001:10001
# Validate actual Chromium sandbox with the pinned image and host kernel; never disable sandbox as fallback.
