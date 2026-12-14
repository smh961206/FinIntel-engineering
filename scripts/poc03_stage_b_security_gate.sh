#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-03"
output_dir=${1:-"$poc_root/artifacts/stage-b-security"}
image=${POC03_IMAGE:-finintel-poc03:stage-b}
platform=${POC03_PLATFORM:-linux/arm64}

case "$platform" in
  linux/arm64|linux/amd64) ;;
  *)
    echo "BLOCKED: unsupported POC03_PLATFORM=$platform" >&2
    exit 2
    ;;
esac

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is required" >&2
  exit 2
}
command -v jq >/dev/null 2>&1 || {
  echo "BLOCKED: jq is required" >&2
  exit 2
}
docker scout version >/dev/null

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing security evidence: $output_dir" >&2
  exit 2
fi
mkdir -p "$output_dir"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)

docker build \
  --platform "$platform" \
  --pull=false \
  --file "$poc_root/container/Dockerfile" \
  --tag "$image" \
  "$poc_root"

docker image inspect "$image" \
  --format '{{.Id}} {{.Os}}/{{.Architecture}} {{index .RepoDigests 0}}' \
  >"$output_dir/image-identity.txt"

docker scout cves \
  --only-severity critical,high \
  --format sarif \
  --output "$output_dir/image-critical-high.sarif.json" \
  "local://$image"

result_count=$(jq '.runs[0].results | length' "$output_dir/image-critical-high.sarif.json")
printf 'critical_high_findings=%s\n' "$result_count" >"$output_dir/result.txt"
if [ "$result_count" -ne 0 ]; then
  echo "FAIL: POC-03 image has $result_count High/Critical findings" >&2
  exit 1
fi

echo "PASS: POC-03 test image has zero High/Critical findings"
