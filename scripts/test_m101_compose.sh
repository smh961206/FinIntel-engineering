#!/bin/bash
# 离线授权验收。只允许独立项目、随机密钥、临时数据库和本地镜像。
set -euo pipefail
unset PYTHONOPTIMIZE
cd "$(dirname "$0")/.."
python_bin="$PWD/backend/.venv/bin/python"
export M101_PROBE="${1:-browser}"
case "$M101_PROBE" in
  browser|channel|web) echo "验收类型 $M101_PROBE" ;;
  *) exit 2 ;;
esac
temporary=$(mktemp -d /tmp/finintel-auth.XXXXXXXX)
project="finintel-m101-$("$python_bin" -c 'import secrets; print(secrets.token_hex(8))')"
export FININTEL_SECRET_DIR="$temporary/secrets" FININTEL_DATA_DIR="$temporary/data"
mkdir -p "$temporary/data/"{media,exports,models,backups}
overrides=(-f deploy/ci/m101-auth.compose.yaml)
services=(api collector)
if [[ "$M101_PROBE" != channel ]]; then
  overrides+=(-f deploy/ci/m101-sandbox.compose.yaml)
fi
if [[ "$M101_PROBE" == web ]]; then
  overrides+=(-f deploy/ci/m101-web.compose.yaml)
  services+=(worker scheduler web)
  export FININTEL_PORT=8080 FININTEL_BIND=127.0.0.1
  export FININTEL_PUBLIC_ORIGIN=http://127.0.0.1:8080 FININTEL_ALLOWED_ORIGINS=http://127.0.0.1:8080
  (cd apps/web && pnpm build)
fi
compose() {
  docker compose -p "$project" --env-file .env.example -f compose.yaml \
    "${overrides[@]}" "$@"
}
started=0
finish() {
  if [[ "$started" == 1 ]]; then
    compose down --timeout 12
  fi
  "$python_bin" -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$temporary"
}
trap finish EXIT
"$python_bin" scripts/init_local_secrets.py --directory "$FININTEL_SECRET_DIR" --confirm-local-init >/dev/null
check_config() {
compose config --format json | "$python_bin" -c '
import json,os,sys
cfg=json.load(sys.stdin)
assert cfg["name"]==sys.argv[1]
collector=cfg["services"]["collector"]
assert collector["user"]=="10001:10001" and collector["read_only"]
assert collector["cap_drop"]==["ALL"] and not collector.get("cap_add")
assert not collector.get("privileged") and not collector.get("pid")
expected_opts={"no-new-privileges:true"}
if os.environ["M101_PROBE"]!="channel":
    expected_opts.add("seccomp=./deploy/ci/m101-seccomp.json")
if sys.argv[2]=="rollback":
    assert set(collector["security_opt"])=={"no-new-privileges:true"}
    assert collector["command"]==["python","-m","finintel.entrypoints.collector"]
    assert not any(v for k,v in collector["environment"].items() if k.startswith("M101_"))
    assert not any("/app/m101_" in m["target"] for m in collector["volumes"])
    assert "finintel.main:app" in cfg["services"]["api"]["command"]
else:
    assert set(collector["security_opt"])==expected_opts
assert set(collector["networks"])=={"database"}
assert collector["restart"]=="no"
assert not collector.get("devices")
assert __debug__
services=["api","collector","migrate","recover","db"]
if os.environ["M101_PROBE"]=="web":
    services+=["web","worker","scheduler"]
    runner=cfg["services"]["web-check"]
    assert runner["network_mode"]=="service:web" and not runner.get("secrets")
    assert runner["cap_drop"]==["ALL"] and set(runner["security_opt"])==expected_opts
    assert runner["read_only"] and runner["user"]=="10001:10001"
    assert not runner.get("ports") and not runner.get("privileged")
    assert set(cfg["services"]["web"]["networks"])=={"frontend"}
for name in services:
    service=cfg["services"][name]
    assert not service.get("ports")
    assert all(cfg["networks"][key].get("internal") for key in service["networks"])
    for secret in service.get("secrets",[]):
        assert os.path.dirname(cfg["secrets"][secret["source"]]["file"]) == os.environ["FININTEL_SECRET_DIR"]
    for mount in service.get("volumes",[]):
        if mount["type"]=="volume":
            assert name in ("collector","api") and mount["source"]=="auth_socket"
            assert bool(mount.get("read_only")) == (name=="api")
        elif mount["type"]=="bind" and not mount.get("read_only"):
            assert mount["source"].startswith(os.environ["FININTEL_DATA_DIR"]+"/")
assert "/var/lib/postgresql/data" in cfg["services"]["db"]["tmpfs"]
assert cfg["volumes"]["auth_socket"]["name"]==sys.argv[1]+"_auth_socket"
print("通过：临时库、独立密钥目录、仅内部网络、无端口映射")
' "$project" "$1"
}
check_config auth
started=1
if ! compose up -d --pull never --no-build --wait --wait-timeout 120 "${services[@]}"; then
  compose ps -a
  compose logs --tail 60 collector api migrate recover | grep -E 'Error|Failed|failed|sandbox|denied|Permission' | cut -c1-180 || true
  exit 1
fi
if [[ "$M101_PROBE" == web ]]; then
  compose run --rm -T --no-deps --pull never web-check bind
  compose restart -t 12 collector api
  compose up -d --no-deps --pull never --no-build --wait --wait-timeout 90 collector api
  compose run --rm -T --no-deps --pull never web-check reuse
  switch_web() {
    check_config "$1"
    compose up -d --no-deps --force-recreate --no-build --pull never --wait --wait-timeout 90 collector api
    if [[ "$1" == rollback ]]; then
      compose exec -T api python -c 'from finintel.auth.channel import SOCKET; assert not SOCKET.exists()'
    fi
    # 重新解析 API 容器地址，保留临时数据库和原有授权卷。
    compose up -d --no-deps --force-recreate --no-build --pull never --wait --wait-timeout 60 web
    compose run --rm -T --no-deps --pull never web-check "$1"
  }
  auth_overrides=("${overrides[@]}")
  overrides+=(-f deploy/ci/m101-rollback.compose.yaml)
  switch_web rollback
  overrides=("${auth_overrides[@]}")
  switch_web restored
  exit 0
fi
probe() {
  compose exec -T api python /app/m101_probe.py "$1"
  if [[ "$M101_PROBE" == browser && ( "$1" == start || "$1" == before-crash ) ]]; then
    compose exec -T collector python /app/m101_sandbox.py
  fi
}
probe start
compose stop -t 12 collector
probe stopped
compose up -d --pull never --no-build --no-deps --wait --wait-timeout 60 collector
probe restarted
probe before-crash
compose kill -s SIGKILL collector
compose up -d --pull never --no-build --no-deps --wait --wait-timeout 60 collector
probe after-crash
