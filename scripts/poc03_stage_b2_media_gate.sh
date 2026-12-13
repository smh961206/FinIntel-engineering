#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output_dir=${1:-"$repo_root/docs/development/poc/POC-03/evidence/stage-b2-reauthorization/media-gate"}
image=${POC03_IMAGE:-finintel-poc03:stage-b2-final}

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing media gate evidence: $output_dir" >&2
  exit 2
fi
mkdir -p "$output_dir"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
chmod 0777 "$output_dir"

docker run --rm \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,nosuid,size=1g \
  --mount "type=bind,source=$output_dir,target=/output" \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 2g \
  --cpus 2 \
  --env HOME=/tmp/home \
  "$image" \
  python -m finintel_poc03.media_fixture_gate \
  --output /output
