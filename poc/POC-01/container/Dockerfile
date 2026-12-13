FROM python:3.12-slim-trixie@sha256:d85015f061f0c189e6cc615135bf107d344b9eedcfaaf9d13c45aca0377c6a35

# POC-01 run observed: ffmpeg 7:7.1.6-0+deb13u1, procps 2:4.0.4-9.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates ffmpeg procps \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app /data /source-data \
    && chown -R app:app /app /data /source-data

COPY --chown=app:app finintel_poc01 /app/finintel_poc01

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 10001:10001
WORKDIR /app
