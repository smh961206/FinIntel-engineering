ARG NODE_IMAGE=node:22.22.0-bookworm-slim@sha256:dd9d21971ec4395903fa6143c2b9267d048ae01ca6d3ea96f16cb30df6187d94
ARG NGINX_IMAGE=alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc
FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY apps/web/ ./
COPY openapi.yaml /openapi.yaml
COPY scripts/m101_handoff_client.ts /scripts/
COPY docs/development/M1-01/handoff.generated.d.ts /docs/development/M1-01/
COPY docs/design/design-tokens.json /docs/design/
RUN pnpm build
FROM ${NGINX_IMAGE}
# 先保留 Compose tmpfs 使用的 101:101，避免升级 BusyBox 时 klogd 动态占用。
RUN --mount=type=cache,target=/var/cache/apk,sharing=locked \
    addgroup -S -g 101 nginx \
    && adduser -S -D -H -u 101 -G nginx nginx \
    && apk upgrade --no-cache \
    && apk add --no-cache 'nginx=1.30.9-r0' ca-certificates \
    && test "$(id -u nginx):$(id -g nginx)" = "101:101" \
    && rm -f /etc/nginx/http.d/default.conf
COPY deploy/nginx/nginx.conf /etc/nginx/nginx.conf
COPY deploy/nginx/default.conf /etc/nginx/conf.d/finintel.conf
COPY --from=build /app/dist/ /usr/share/nginx/html/
USER 101
STOPSIGNAL SIGQUIT
EXPOSE 8080
CMD ["nginx", "-g", "daemon off;"]
