#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm --pull never --network none --user 10001:10001 --init --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true --security-opt seccomp=./deploy/ci/m101-seccomp.json \
  --shm-size 512m --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --tmpfs /home/finintel:rw,nosuid,uid=10001,gid=10001,mode=0700,size=128m \
  -v "$PWD/backend/src:/app/src:ro" -v "$PWD/backend/tests/m101_certificate.py:/app/m101_certificate.py:ro" \
  -v "$PWD/scripts/m101_sandbox.py:/app/m101_sandbox.py:ro" \
  -v "$PWD/scripts/m101_gateway_check.py:/app/check.py:ro" -e PYTHONPATH=/app/src \
  finintel-collector:linux-arm64 python /app/check.py
