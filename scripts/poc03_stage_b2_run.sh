#!/bin/sh
set -eu

if [ "$#" -lt 7 ]; then
  echo "usage: $0 MODE PLATFORM TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR" >&2
  echo "MODE: auth|bind|discover|record; use '-' for CREDENTIAL_ID on public pages" >&2
  echo "POC03_BILIBILI_MEDIA: auto|flv|hls (default auto)" >&2
  echo "POC03_DOUYIN_MEDIA: flv|hls (default flv)" >&2
  exit 2
fi

mode=$1
platform=$2
target=$3
credential_id=$4
output_dir=$5
state_dir=$6
media_dir=$7
image=${POC03_IMAGE:-finintel-poc03:stage-b2}
approval_reference=${POC03_APPROVAL_REFERENCE:-}
duration_s=${POC03_LIVE_SECONDS:-180}
media_preference=${POC03_BILIBILI_MEDIA:-auto}
douyin_media=${POC03_DOUYIN_MEDIA:-flv}
auto_login=${POC03_AUTO_LOGIN:-1}
login_timeout_s=${POC03_LOGIN_TIMEOUT:-900}

if [ -z "$approval_reference" ]; then
  echo "POC03_APPROVAL_REFERENCE is required for audit traceability" >&2
  exit 2
fi

case "$mode" in
  auth|bind|discover|record) ;;
  *)
    echo "unsupported mode: $mode" >&2
    exit 2
    ;;
esac

case "$platform" in
  bilibili|douyin) ;;
  *)
    echo "unsupported platform: $platform" >&2
    exit 2
    ;;
esac

mkdir -p "$output_dir" "$state_dir/sessions" "$state_dir/secrets" "$media_dir"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
state_dir=$(CDPATH= cd -- "$state_dir" && pwd)
media_dir=$(CDPATH= cd -- "$media_dir" && pwd)

set -- docker run
set -- "$@" --rm --network bridge \
  --read-only \
  --tmpfs /tmp:rw,nosuid,size=1g \
  --mount "type=bind,source=$output_dir,target=/output" \
  --mount "type=bind,source=$state_dir,target=/state" \
  --mount "type=bind,source=$media_dir,target=/media" \
  --shm-size=1g \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 2g \
  --cpus 2 \
  --env HOME=/tmp/home

if [ -n "${POC03_DOUYIN_MS_TOKEN:-}" ]; then
  set -- "$@" --env POC03_DOUYIN_MS_TOKEN
fi
set -- "$@" "$image" \
  python -m finintel_poc03.stage_b2 \
  --mode "$mode" \
  --platform "$platform" \
  --target-url "$target" \
  --output-dir /output \
  --media-dir /media \
  --approval-reference "$approval_reference" \
  --duration-s "$duration_s" \
  --media-preference "$media_preference" \
  --douyin-media "$douyin_media" \
  --login-timeout-s "$login_timeout_s"

if [ "$auto_login" = "1" ]; then
  set -- "$@" --auto-login
else
  set -- "$@" --no-auto-login
fi

if [ "$credential_id" != "-" ]; then
  set -- "$@" \
    --credential-id "$credential_id" \
    --state-dir /state/sessions \
    --key-file "/state/secrets/poc03-$platform.key"
fi

"$@"
