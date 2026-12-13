ARG PYTHON_IMAGE=ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
FROM ${PYTHON_IMAGE}

ARG PG_CLIENT_VERSION=17.12-1.pgdg24.04+1
ARG PG_CLIENT_COMMON_VERSION=297.pgdg24.04+1
ARG LIBPQ_VERSION=19.0-2.pgdg24.04+1

LABEL org.opencontainers.image.title="FinIntel PG17 maintenance client"
LABEL org.opencontainers.image.description="Minimal psql/pg_dump/pg_restore client for backup and restore maintenance"

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y \
        --no-install-recommends ca-certificates curl gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl --fail --silent --show-error \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt noble-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 update \
    && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y \
        --no-install-recommends \
        "postgresql-client-17=${PG_CLIENT_VERSION}" \
        "postgresql-client-common=${PG_CLIENT_COMMON_VERSION}" \
        "libpq5=${LIBPQ_VERSION}" \
    && DEBIAN_FRONTEND=noninteractive apt-get purge -y curl gnupg \
    && DEBIAN_FRONTEND=noninteractive apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 finintel \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin finintel

# The image never runs the PostgreSQL server. UID 10001 requires no write access
# to the container root filesystem.
USER 10001:10001
ENTRYPOINT ["psql"]
