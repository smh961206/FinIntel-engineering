#!/bin/bash
# 不挂载密钥、服务套接字或网络出口，仅运行合成页面测试。
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm -i --pull never --network none \
  --user 10001:10001 --init --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --security-opt seccomp=./deploy/ci/m101-seccomp.json \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=256m,mode=1777 \
  --tmpfs /home/finintel:rw,noexec,nosuid,nodev,size=96m,uid=10001,gid=10001,mode=0700 \
  --shm-size=256m \
  -v "$PWD/backend/src:/probe/src:ro" \
  -v "$PWD/scripts/test_m101_web_handoff.py:/probe/test.py:ro" \
  -v "$PWD/scripts/m101_sandbox.py:/probe/m101_sandbox.py:ro" \
  -v "$PWD/scripts/m101_platform_fixture.py:/probe/m101_platform_fixture.py:ro" \
  -v "$PWD/scripts/m101_web_handoff.py:/probe/m101_web_handoff.py:ro" \
  -v "$PWD/scripts/m101_web_handoff.html:/probe/m101_web_handoff.html:ro" -e PYTHONPATH=/probe/src  \
  --entrypoint python finintel-collector:linux-arm64 /probe/test.py
