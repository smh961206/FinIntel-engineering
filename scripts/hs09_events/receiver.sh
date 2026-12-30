#!/bin/sh
# 仅创建本轮专属接收端，禁止覆盖既有目录或容器。
set -eu
umask 077
root="$HOME/.local/share/hs09-prod"
name=hs-prod-events
case "${1:-}" in
  smoke) root=$(mktemp -d "$HOME/.local/share/hs09-test.XXXXXXXX"); name="hs09-test-${root##*.}";;
  events) test "${COORD_TARGET:-}" = "windows/hs09-events"
          test "${COORD_REVISION:-}" = "$(git rev-parse HEAD)"
          test "${COORD_BASELINE:-}" = "hs09-none-d441dce6afbb-collector39403729f06c"
          test ! -e "$root" && test ! -L "$root" || exit 3
          mkdir -m700 "$root";;
  *) exit 2;;
esac
docker info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"'
install -m 0440 "$(dirname "$0")/receive.py" "$root/receive.py"
mkdir -m0770 "$root/channel"
id=$(docker run -d --name "$name" --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:0 --memory 64m --pids-limit 16 --cpus 0.15 --entrypoint /usr/bin/python3 \
  --log-driver json-file --log-opt max-size=1m --log-opt max-file=2 \
  --mount "type=bind,source=$root/receive.py,target=/receive.py,readonly" \
  --mount "type=bind,source=$root/channel,target=/channel" \
  sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0 -I -B /receive.py sink)
if [ "$1" = smoke ]; then
    trap 'docker stop -t 3 "$id" >/dev/null; docker rm "$id" >/dev/null; unlink "$root/receive.py"; if [ -S "$root/channel/events.sock" ]; then unlink "$root/channel/events.sock"; fi; rmdir "$root/channel" "$root"' EXIT
fi
for _ in 1 2 3 4 5; do test ! -S "$root/channel/events.sock" || break; sleep 1; done
test -S "$root/channel/events.sock"
test "$(docker inspect -f '{{.State.Running}} {{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{.Config.User}}' "$id")" = 'true none true 65534:0'
if [ "$1" = smoke ]; then
    line=$(printf '{"ts":"%s","service":"gateway","status":"unknown"}' "$(date -u +%FT%TZ)")
    printf '%s\n%s\n' "$line" "$line" | /usr/bin/python3 -I -B "$root/receive.py" events
    if printf '%s\n' "${line%\}},\"message\":\"synthetic\"}" | /usr/bin/python3 -I -B "$root/receive.py" events; then exit 4; fi
    sleep 1
    test "$(docker logs "$id" 2>&1)" = "$line"
    echo '隔离容器验收通过，重复事件无新增，额外字段被拒'
else
    test "$(docker inspect -f '{{.RestartCount}}' "$id")" = 0
    docker update --restart unless-stopped "$id" >/dev/null
    printf 'receiver-ready %.12s\n' "$id"
fi
