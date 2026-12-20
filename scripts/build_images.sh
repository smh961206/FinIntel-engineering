#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
platform=${FININTEL_BUILD_PLATFORM:-linux/arm64}
tag_suffix=$(printf '%s' "$platform" | tr '/' '-')

cd "$repo_root"

docker buildx build \
  --platform "$platform" \
  --target runtime \
  --tag "finintel-backend:${tag_suffix}" \
  --load \
  --file deploy/docker/backend.Dockerfile \
  .

docker buildx build \
  --platform "$platform" \
  --target collector \
  --tag "finintel-collector:${tag_suffix}" \
  --load \
  --file deploy/docker/backend.Dockerfile \
  .

docker build \
  --platform "$platform" \
  --network none \
  --pull=false \
  --build-arg "FININTEL_IMAGE_TAG=${tag_suffix}" \
  --tag "finintel-playback-api:${tag_suffix}" \
  --file deploy/docker/playback.Dockerfile \
  deploy/docker

docker buildx build \
  --platform "$platform" \
  --tag "finintel-web:${tag_suffix}" \
  --load \
  --file deploy/docker/web.Dockerfile \
  .

docker buildx build \
  --platform "$platform" \
  --tag "finintel-maintenance:${tag_suffix}" \
  --load \
  --file deploy/docker/maintenance.Dockerfile \
  .
