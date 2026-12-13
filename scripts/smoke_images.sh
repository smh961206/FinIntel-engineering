#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
platform=${FININTEL_BUILD_PLATFORM:-linux/arm64}
tag_suffix=$(printf '%s' "$platform" | tr '/' '-')
web_container=finintel-web-smoke

cd "$repo_root"

for image in \
  "finintel-backend:${tag_suffix}" \
  "finintel-collector:${tag_suffix}" \
  "finintel-web:${tag_suffix}"
do
  actual_platform=$(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}')
  if [ "$actual_platform" != "linux/arm64" ]; then
    echo "FAIL: $image expected linux/arm64, got $actual_platform" >&2
    exit 1
  fi
done

docker run --rm \
  --network none \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --entrypoint python \
  "finintel-backend:${tag_suffix}" \
  -c 'from importlib.metadata import version; from finintel.main import app; assert version("procrastinate") == "3.12.0"; print(app.title, version("fastapi"), version("procrastinate"))'

docker run --rm \
  --network none \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --entrypoint python \
  "finintel-collector:${tag_suffix}" \
  -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); page=b.new_page(); page.set_content("<title>FinIntel ARM64</title>"); assert page.title() == "FinIntel ARM64"; b.close(); p.stop(); print("chromium sandbox launch ok")'

docker run --rm \
  --network none \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --entrypoint sh \
  "finintel-backend:${tag_suffix}" \
  -c 'ffmpeg -version >/dev/null && psql --version | grep -E " 17\\."'

docker rm -f "$web_container" >/dev/null 2>&1 || true
docker run --rm -d \
  --name "$web_container" \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --add-host api:127.0.0.1 \
  --publish 127.0.0.1::8080 \
  "finintel-web:${tag_suffix}" >/dev/null

cleanup() {
  docker rm -f "$web_container" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

port_mapping=$(docker port "$web_container" 8080/tcp)
host_port=${port_mapping##*:}
attempt=0
until curl --fail --silent "http://127.0.0.1:${host_port}/healthz" | grep -qx "ok"; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 20 ]; then
    echo "FAIL: web health check did not pass" >&2
    docker logs "$web_container" >&2
    exit 1
  fi
  sleep 0.5
done

curl --fail --silent --head "http://127.0.0.1:${host_port}/" | grep -qi "content-security-policy"
echo "PASS: linux/arm64 backend, collector Chromium, FFmpeg, PostgreSQL client and read-only web smoke"
