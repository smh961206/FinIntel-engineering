#!/bin/sh
set -eu

if [ "$#" -lt 6 ]; then
  echo "usage: $0 PLATFORM TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR APPROVAL_REFERENCE" >&2
  exit 2
fi

platform=$1
target=$2
credential_id=$3
output_dir=$4
state_dir=$5
approval_reference=$6
image=${POC03_IMAGE:-finintel-poc03:stage-b3}
detach=${POC03_DETACH:-0}
timeout_s=${POC03_LOGIN_TIMEOUT:-900}

case "$platform" in
  bilibili|douyin) ;;
  *)
    echo "unsupported platform: $platform" >&2
    exit 2
    ;;
esac

if [ -z "$approval_reference" ]; then
  echo "approval reference is required" >&2
  exit 2
fi

mkdir -p "$output_dir" "$state_dir/sessions" "$state_dir/secrets"
chmod 0777 "$output_dir" "$state_dir/sessions" "$state_dir/secrets"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
state_dir=$(CDPATH= cd -- "$state_dir" && pwd)
container_name="poc03-$platform-login-$(date -u +%Y%m%d%H%M%S)"

set -- docker run
if [ "$detach" = "1" ]; then
  set -- "$@" --detach --name "$container_name"
fi
set -- "$@" --rm --network bridge \
  --read-only \
  --tmpfs /tmp:rw,nosuid,size=1g \
  --mount "type=bind,source=$output_dir,target=/output" \
  --mount "type=bind,source=$state_dir,target=/state" \
  --shm-size=1g \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 2g \
  --cpus 2 \
  --env HOME=/tmp/home \
  "$image" \
  python -m finintel_poc03.stage_b3_auth \
  --platform "$platform" \
  --target-url "$target" \
  --credential-id "$credential_id" \
  --state-dir /state/sessions \
  --key-file "/state/secrets/poc03-$platform.key" \
  --output-dir /output \
  --approval-reference "$approval_reference" \
  --timeout-s "$timeout_s"

"$@"
