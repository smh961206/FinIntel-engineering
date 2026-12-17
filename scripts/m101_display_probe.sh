#!/bin/bash
# 只共享本次创建的临时显示目录，不挂载宿主桌面或业务卷。
set -euo pipefail
cd "$(dirname "$0")/.."
image=finintel-collector:linux-arm64
shared=$(docker volume create --driver local --opt type=tmpfs --opt device=tmpfs \
  --opt o=size=1m,uid=10001,gid=10001,mode=0700)
display=""
cleanup() {
  if [[ -n "$display" ]]; then docker stop -t 2 "$display" >/dev/null || true; fi
  docker volume rm "$shared" >/dev/null
}
trap cleanup EXIT
common=(--pull=never --rm -i --init --network none --read-only --user 10001:10001
    --hostname m101-probe --cap-drop ALL --security-opt no-new-privileges
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=256m,mode=1777
    --tmpfs /home/finintel:rw,noexec,nosuid,nodev,size=96m,uid=10001,gid=10001,mode=0700
    --shm-size=256m --entrypoint /bin/sh)
send_probe() {
  COPYFILE_DISABLE=1 tar --format ustar -C scripts -cf - m101_display_probe.py m101_sandbox.py
}
display=$(docker run -d "${common[@]}" \
    --tmpfs /var/lib/xkb:rw,noexec,nosuid,nodev,size=4m,uid=10001,gid=10001,mode=0700 \
    --mount "type=volume,src=$shared,dst=/tmp/.X11-unix,volume-nocopy" \
    "$image" -ec 'cd /tmp; for i in $(seq 100); do
        if test -f /tmp/installed; then exec python m101_display_probe.py display; fi
        sleep 0.1
    done; exit 1')
send_probe | docker exec -i "$display" sh -ec 'cd /tmp; tar -xf -; touch installed'
send_probe | docker run "${common[@]}" \
    --security-opt "seccomp=$PWD/deploy/ci/m101-seccomp.json" \
    --mount "type=volume,src=$shared,dst=/tmp/.X11-unix,volume-nocopy,readonly" \
    "$image" -ec 'cd /tmp; tar -xf -; for i in $(seq 100); do
        if test -f /tmp/.X11-unix/ready; then exec timeout 60 python m101_display_probe.py; fi
        sleep 0.1
    done; exit 1'
