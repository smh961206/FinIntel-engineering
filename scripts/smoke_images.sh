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
  "finintel-playback-api:${tag_suffix}" \
  "finintel-web:${tag_suffix}" \
  "finintel-maintenance:${tag_suffix}"
do
  actual_platform=$(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}')
  if [ "$actual_platform" != "$platform" ]; then
    echo "FAIL: $image expected $platform, got $actual_platform" >&2
    exit 1
  fi
done

docker run --rm \
  --network none \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --entrypoint sh \
  "finintel-backend:${tag_suffix}" \
  -c 'python -c "from importlib.metadata import version; from finintel.main import app; import pyexpat; assert version(\"procrastinate\") == \"3.12.0\"; print(app.title, version(\"fastapi\"), version(\"procrastinate\"), pyexpat.EXPAT_VERSION)" && ldd /usr/bin/python3 | grep -q libexpat.so.1 && ! command -v uv && ! command -v ffmpeg && ! command -v psql'

docker run --rm \
  --network none \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --entrypoint sh \
  "finintel-playback-api:${tag_suffix}" \
  -ec 'ffmpeg -version >/dev/null; ffprobe -version >/dev/null
    ffmpeg -nostdin -v error -f lavfi -i testsrc2=size=128x72:rate=10 -f lavfi -i sine=frequency=440 -t 1 -c:v libx264 -c:a aac /tmp/source.mkv
    ffmpeg -nostdin -v error -i /tmp/source.mkv -map 0:v:0 -map 0:a:0 -c copy -movflags +faststart /tmp/replay.mp4
    ffprobe -v error -show_entries stream=codec_name -of csv=p=0 /tmp/replay.mp4 | grep -qx h264
    ffprobe -v error -show_entries stream=codec_name -of csv=p=0 /tmp/replay.mp4 | grep -qx aac
    ffmpeg -nostdin -v error -xerror -i /tmp/replay.mp4 -f null -'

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
  "finintel-collector:${tag_suffix}" \
  -c 'ffmpeg -version >/dev/null && ! command -v pip && ! command -v virtualenv && ! dpkg-query -s gstreamer1.0-plugins-bad >/dev/null 2>&1 && ! dpkg-query -s libgstreamer-plugins-bad1.0-0 >/dev/null 2>&1'

docker run --rm \
  --network none \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --entrypoint sh \
  "finintel-maintenance:${tag_suffix}" \
  -c 'psql --version | grep -q "17\.12" && pg_dump --version | grep -q "17\.12" && pg_restore --version | grep -q "17\.12" && ! command -v ffmpeg'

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
docker exec "$web_container" sh -c '! command -v curl && command -v wget >/dev/null'
echo "PASS: ${platform} backend, playback API, collector, web and PG17 maintenance-client smoke"
