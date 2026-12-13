#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-01"
python_bin=${PYTHON:-python3}
chrome_bin=${POC01_CHROME_PATH:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}

if [ "$#" -eq 0 ]; then
  output_dir="$poc_root/artifacts/run-$(date -u +%Y%m%dT%H%M%SZ)"
else
  output_dir=$1
fi

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi

mkdir -p "$output_dir/evidence" "$output_dir/raw"

command -v ffmpeg >/dev/null 2>&1 || {
  echo "BLOCKED: ffmpeg is required" >&2
  exit 2
}
command -v ffprobe >/dev/null 2>&1 || {
  echo "BLOCKED: ffprobe is required" >&2
  exit 2
}
test -x "$chrome_bin" || {
  echo "BLOCKED: Google Chrome executable not found: $chrome_bin" >&2
  exit 2
}

runner_pid=
cleanup() {
  if [ -n "$runner_pid" ] && kill -0 "$runner_pid" 2>/dev/null; then
    kill -TERM "$runner_pid" 2>/dev/null || true
    wait "$runner_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

cd "$poc_root"
PYTHONPATH="$poc_root${PYTHONPATH:+:$PYTHONPATH}" \
  "$python_bin" -m finintel_poc01.runner \
  --output "$output_dir" \
  --external-browser \
  >"$output_dir/raw/runner.stdout.log" \
  2>"$output_dir/raw/runner.stderr.log" &
runner_pid=$!

browser_request="$output_dir/raw/browser-request.json"
attempt=0
while [ ! -f "$browser_request" ]; do
  if ! kill -0 "$runner_pid" 2>/dev/null; then
    wait "$runner_pid" || exit $?
  fi
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 420 ]; then
    echo "BLOCKED: browser phase was not reached within 420 seconds" >&2
    exit 3
  fi
  sleep 1
done

browser_url=$("$python_bin" -c \
  'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["page_url"])' \
  "$browser_request")
screenshot_path=$("$python_bin" -c \
  'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["screenshot_path"])' \
  "$browser_request")
profile_path=$("$python_bin" -c \
  'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["profile_path"])' \
  "$browser_request")

"$chrome_bin" \
  --headless=new \
  --disable-background-networking \
  --disable-component-update \
  --disable-default-apps \
  --disable-extensions \
  --disable-sync \
  --metrics-recording-only \
  --no-first-run \
  --no-default-browser-check \
  "--host-resolver-rules=MAP * 127.0.0.1, EXCLUDE 127.0.0.1" \
  --autoplay-policy=no-user-gesture-required \
  --user-data-dir "$profile_path" \
  --virtual-time-budget=15000 \
  --window-size=900,650 \
  "--screenshot=$screenshot_path" \
  "$browser_url" \
  >"$output_dir/raw/chrome.stdout.log" \
  2>"$output_dir/raw/chrome.stderr.log"

wait "$runner_pid"
runner_pid=
echo "POC-01 evidence: $output_dir"
