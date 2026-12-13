ARG PLAYWRIGHT_IMAGE=mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.27@sha256:143b40f4ab56a780f43377604702107b5a35f83a4453daf1e4be691358718a6a

FROM ${UV_IMAGE} AS uv-bin
FROM ${PLAYWRIGHT_IMAGE}

COPY --from=uv-bin /uv /uvx /usr/local/bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH \
    HOME=/home/poc03 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get purge -y \
        gstreamer1.0-plugins-bad \
        libgstreamer-plugins-bad1.0-0 \
    && DEBIAN_FRONTEND=noninteractive apt-get autoremove -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 poc03 \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin poc03

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-install-project

COPY --chown=10001:10001 finintel_poc03 ./finintel_poc03
COPY --chown=10001:10001 fixtures ./fixtures
COPY --chown=10001:10001 tests ./tests
RUN uv sync --locked

# The upstream Playwright image ships virtualenv 21.15.14 only for image
# maintenance. Its bundled SBOM references vulnerable certifi 2026.1.4 and is
# not used by this POC's locked /app/.venv runtime.
RUN rm -rf \
    /usr/local/lib/python3.12/dist-packages/virtualenv \
    /usr/local/lib/python3.12/dist-packages/virtualenv-*.dist-info \
    /usr/local/lib/python3.12/dist-packages/setuptools \
    /usr/local/lib/python3.12/dist-packages/setuptools-*.dist-info \
    /usr/local/lib/python3.12/dist-packages/pkg_resources \
    /usr/local/lib/python3.12/dist-packages/pip \
    /usr/local/lib/python3.12/dist-packages/pip-*.dist-info \
    /usr/local/bin/virtualenv \
    /usr/local/bin/easy_install* \
    /usr/local/bin/pip*

USER 10001:10001

# Browser sandbox remains enabled. Never add --no-sandbox as a fallback.
