# DESIGN TEMPLATE: requires backend/pyproject.toml, uv.lock, and actual package code.
ARG UV_IMAGE
ARG PYTHON_IMAGE
FROM ${UV_IMAGE} AS uv-bin
FROM ${PYTHON_IMAGE} AS runtime
COPY --from=uv-bin /uv /uvx /usr/local/bin/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/app/.venv PATH=/app/.venv/bin:$PATH HOME=/home/finintel
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates ffmpeg postgresql-client-17 && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 finintel && useradd -u 10001 -g 10001 -m finintel
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/ ./
RUN uv sync --locked --no-dev
COPY config/ /app/config/
COPY prompts/ /app/prompts/
COPY schemas/ /app/schemas/
COPY openapi.yaml /app/openapi.yaml
USER 10001:10001
FROM runtime AS collector
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN python -m playwright install --with-deps chromium && chmod -R a+rX /ms-playwright && rm -rf /var/lib/apt/lists/*
USER 10001:10001
# Validate actual Chromium sandbox with the pinned image and host kernel; never disable sandbox as fallback.
