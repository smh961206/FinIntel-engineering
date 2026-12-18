#!/bin/bash
# 本地构建的演练前端从标准输入进入临时容器，不暴露宿主端口。
set -euo pipefail
cd "$(dirname "$0")/.."
# 只渲染 Compose 默认值，不加载本机 .env 或执行部署。
env -i PATH="$PATH" HOME="$HOME" FININTEL_SECRET_DIR=/nonexistent/m101 \
  FININTEL_DB_IMAGE=offline/db FININTEL_PYTHON_IMAGE=offline/python FININTEL_UV_IMAGE=offline/uv \
  FININTEL_PLAYWRIGHT_IMAGE=offline/playwright FININTEL_NGINX_IMAGE=offline/nginx \
  FININTEL_NODE_IMAGE=offline/node docker compose --env-file /dev/null \
  -f compose.yaml -f deploy/auth.compose.yaml -f deploy/auth-local.compose.yaml \
  config --format json | python3 -c '
import json,sys
cfg=json.load(sys.stdin)
services=cfg["services"]
c=services["collector"]
assert __debug__
assert c["command"]==["python","-m","finintel.entrypoints.auth_collector"]
assert c["user"]=="10001:10001" and c["read_only"]
assert c["cap_drop"]==["ALL"] and not c.get("cap_add")
assert not any(c.get(k) for k in ("ports","privileged","devices","pid","network_mode"))
assert set(c["security_opt"])=={"no-new-privileges:true","seccomp=./deploy/ci/m101-seccomp.json"}
assert set(c["networks"])=={"database"} and cfg["networks"]["database"]["internal"]
assert set(services["auth-egress"]["networks"])=={"egress"}
for service,target,source,ro in [
    ("collector","/run/finintel-egress","auth_egress",True),
    ("auth-egress","/run/finintel-auth","auth_egress",False),
    ("collector","/run/finintel-auth","auth_socket",False),
    ("api","/run/finintel-auth","auth_socket",True),
]:
    mount=next(m for m in services[service]["volumes"] if m["target"]==target)
    assert mount["source"]==source and mount.get("read_only",False)==ro
assert not any(services[s].get("ports") for s in ("api","auth-egress"))
assert {p["host_ip"] for p in services["web"]["ports"]}=={"127.0.0.1"}
print("通过：本机授权 Compose 默认配置、网络、端口及套接字卷")
'
mounts=()
for name in m101_{handoff_{collector,http,server,wire},platform_fixture,qr_diagnostic,sandbox,web_handoff} test_m101_handoff_{container,process}; do
  mounts+=(-v "$PWD/scripts/$name.py:/probe/scripts/$name.py:ro")
done
(cd apps/web && node build-handoff.mjs) | docker run --rm -i --pull never --network none \
  --user 10001:10001 --init --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --security-opt seccomp=./deploy/ci/m101-seccomp.json \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m,mode=1777 \
  --tmpfs /home/finintel:rw,noexec,nosuid,nodev,size=128m,uid=10001,gid=10001,mode=0700 \
  --shm-size=512m -e PYTHONPATH=/probe/backend/src \
  -v "$PWD/backend/src:/probe/backend/src:ro" "${mounts[@]}" \
  -v "$PWD/scripts/m101_web_handoff.html:/probe/scripts/m101_web_handoff.html:ro" \
  --entrypoint python finintel-collector:linux-arm64 /probe/scripts/test_m101_handoff_container.py
