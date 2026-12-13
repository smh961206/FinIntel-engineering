#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
platform=${FININTEL_BUILD_PLATFORM:-linux/arm64}
tag_suffix=$(printf '%s' "$platform" | tr '/' '-')

docker run --rm \
  --network none \
  --init \
  --ipc=host \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=512m \
  --env HOME=/tmp \
  --volume "$repo_root/scripts/collector_media_smoke.py:/opt/collector_media_smoke.py:ro" \
  --entrypoint python \
  "finintel-collector:${tag_suffix}" \
  /opt/collector_media_smoke.py
