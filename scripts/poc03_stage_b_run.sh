#!/bin/sh
set -eu

if [ "$#" -lt 6 ]; then
  echo "usage: $0 MODE PLATFORM TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR [MEDIA_DIR]" >&2
  echo "MODE: login|resume|publications|live-capture|bilibili-live-probe" >&2
  exit 2
fi

mode=$1
platform=$2
target=$3
credential_id=$4
output_dir=$5
state_dir=$6
media_dir=${7:-}
image=${POC03_IMAGE:-finintel-poc03:stage-b}
detach=${POC03_DETACH:-0}
authorization_id=${POC03_AUTHORIZATION_ID:-}

if [ -z "$authorization_id" ]; then
  echo "POC03_AUTHORIZATION_ID is required; the runner never creates or extends authorization" >&2
  exit 2
fi

case "$mode" in
  login|resume|publications|live-capture|bilibili-live-probe) ;;
  *)
    echo "unsupported mode: $mode" >&2
    exit 2
    ;;
esac

case "$platform" in
  bilibili)
    login_url=https://passport.bilibili.com/login
    if [ "$mode" = "bilibili-live-probe" ]; then
      login_url=$target
    fi
    ;;
  douyin)
    login_url=$target
    ;;
  *)
    echo "unsupported platform: $platform" >&2
    exit 2
    ;;
esac

mkdir -p "$output_dir" "$state_dir/sessions" "$state_dir/secrets" "$state_dir/budget"
chmod 0777 "$output_dir" "$state_dir/sessions" "$state_dir/secrets" "$state_dir/budget"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
state_dir=$(CDPATH= cd -- "$state_dir" && pwd)

if [ "$mode" = "live-capture" ] || [ "$mode" = "bilibili-live-probe" ]; then
  if [ -z "$media_dir" ]; then
    echo "live-capture requires MEDIA_DIR" >&2
    exit 2
  fi
  mkdir -p "$media_dir"
  chmod 0777 "$media_dir"
  media_dir=$(CDPATH= cd -- "$media_dir" && pwd)
fi

key_file="/state/secrets/poc03-$platform.key"
set -- docker run
if [ "$detach" = "1" ]; then
  set -- "$@" --detach --name "poc03-${platform}-${mode}-$(date -u +%Y%m%d%H%M%S)"
fi
set -- "$@" --rm --network bridge \
  --read-only \
  --tmpfs /tmp:rw,nosuid,size=512m \
  --mount "type=bind,source=$output_dir,target=/output" \
  --mount "type=bind,source=$state_dir,target=/state"
if [ "$mode" = "live-capture" ]; then
  set -- "$@" --mount "type=bind,source=$media_dir,target=/media"
fi
set -- "$@" \
  --shm-size=1g \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 2g \
  --cpus 2 \
  --env HOME=/tmp/home \
  "$image" \
  python -m finintel_poc03.stage_b \
  --mode "$mode" \
  --platform "$platform" \
  --url "$login_url" \
  --target-url "$target" \
  --credential-id "$credential_id" \
  --state-dir /state/sessions \
  --key-file "$key_file" \
  --budget-db /state/budget/request-budget.sqlite3 \
  --authorization-id "$authorization_id" \
  --output-dir /output
if [ "$mode" = "live-capture" ] || [ "$mode" = "bilibili-live-probe" ]; then
  set -- "$@" --media-dir /media --duration-s "${POC03_LIVE_SECONDS:-90}"
fi

"$@"
