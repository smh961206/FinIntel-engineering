#!/bin/bash
# 唯一可写媒体目录为容器内的限容 tmpfs，无宿主机数据卷、无网络。
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm --pull=never --network none --read-only --init \
  --memory=512m --pids-limit=128 --cap-drop ALL --security-opt no-new-privileges \
  --user 10001:10001 --tmpfs /drill:rw,noexec,nosuid,nodev,size=32m,uid=10001,gid=10001,mode=0700 \
  --volume "$PWD/poc/POC-01/finintel_poc01:/probe/finintel_poc01:ro" \
  --env PYTHONPATH=/probe --env PYTHONDONTWRITEBYTECODE=1 --env LC_ALL=C \
  --workdir /drill --entrypoint python finintel-collector:linux-arm64 \
  -m finintel_poc01.disk_drill
