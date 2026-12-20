ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.27@sha256:143b40f4ab56a780f43377604702107b5a35f83a4453daf1e4be691358718a6a
ARG PYTHON_IMAGE=ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0
FROM ${UV_IMAGE} AS uv-bin
FROM ${PYTHON_IMAGE} AS runtime-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv PATH=/app/.venv/bin:$PATH HOME=/home/finintel
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates python3 python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 finintel \
    && useradd -u 10001 -g 10001 -m finintel
WORKDIR /app

FROM runtime-base AS backend-builder
COPY --from=uv-bin /uv /uvx /usr/local/bin/
COPY backend/pyproject.toml backend/README.md backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --locked --no-dev

FROM runtime-base AS runtime
COPY --from=backend-builder /app/.venv ./.venv
COPY backend/ ./
COPY config/ /app/config/
COPY prompts/ /app/prompts/
COPY schemas/ /app/schemas/
COPY openapi.yaml /app/openapi.yaml
RUN install -d -m 0700 -o 10001 -g 10001 /run/finintel-auth
USER 10001:10001

FROM ${PLAYWRIGHT_IMAGE} AS collector-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv PATH=/app/.venv/bin:$PATH HOME=/home/finintel PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates ffmpeg \
    && DEBIAN_FRONTEND=noninteractive apt-get purge -y gstreamer1.0-plugins-bad libgstreamer-plugins-bad1.0-0 \
    && DEBIAN_FRONTEND=noninteractive apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 finintel && useradd -u 10001 -g 10001 -m finintel
WORKDIR /app

FROM collector-base AS collector-builder
COPY --from=uv-bin /uv /uvx /usr/local/bin/
COPY backend/pyproject.toml backend/README.md backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --extra browser
COPY backend/ ./
RUN uv sync --locked --no-dev --extra browser

FROM collector-base AS collector
COPY --from=collector-builder /app/.venv ./.venv
COPY backend/ ./
RUN HOME=/tmp /usr/bin/python3 -m pip uninstall --break-system-packages -y pip virtualenv \
    && rm -rf /usr/local/lib/python3.12/dist-packages/* \
    && rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/virtualenv
COPY config/ /app/config/
COPY prompts/ /app/prompts/
COPY schemas/ /app/schemas/
COPY openapi.yaml /app/openapi.yaml
RUN install -d -m 0700 -o 10001 -g 10001 /run/finintel-auth
USER 10001:10001
# Validate actual Chromium sandbox with the pinned image and host kernel; never disable sandbox as fallback.
