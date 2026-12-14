#!/bin/sh
set -eu

if [ "$#" -lt 7 ]; then
  echo "usage: $0 MODE PLATFORM TARGET CREDENTIAL_ID OUTPUT_DIR STATE_DIR MEDIA_DIR" >&2
  echo "MODE: auth|bind|discover|monitor|record; use '-' for CREDENTIAL_ID on public pages" >&2
  echo "POC03_BILIBILI_MEDIA: auto|flv|hls (default auto)" >&2
  echo "POC03_DOUYIN_MEDIA: flv|hls (default flv)" >&2
  echo "POC03_DOUYIN_STATUS_COOKIE_COMPARE: 0|1 (default 0)" >&2
  echo "POC03_MONITOR_POLL_INTERVAL: seconds (default 30)" >&2
  echo "POC03_MONITOR_MAX_POLLS: 0 for duration-limited (default 0)" >&2
  echo "POC03_MONITOR_MAX_SECONDS: default 3600" >&2
  echo "POC03_MONITOR_RECORD: 0|1 (default 1)" >&2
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
status_cookie_compare=${POC03_DOUYIN_STATUS_COOKIE_COMPARE:-0}
auto_login=${POC03_AUTO_LOGIN:-1}
login_timeout_s=${POC03_LOGIN_TIMEOUT:-900}
monitor_poll_interval_s=${POC03_MONITOR_POLL_INTERVAL:-30}
monitor_offline_confirmation_s=${POC03_MONITOR_OFFLINE_CONFIRMATION:-120}
monitor_max_polls=${POC03_MONITOR_MAX_POLLS:-0}
monitor_max_duration_s=${POC03_MONITOR_MAX_SECONDS:-3600}
monitor_record_on_live=${POC03_MONITOR_RECORD:-1}

if [ -z "$approval_reference" ]; then
  echo "POC03_APPROVAL_REFERENCE is required for audit traceability" >&2
  exit 2
fi

case "$mode" in
  auth|bind|discover|monitor|record) ;;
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
  --login-timeout-s "$login_timeout_s" \
  --monitor-poll-interval-s "$monitor_poll_interval_s" \
  --monitor-offline-confirmation-s "$monitor_offline_confirmation_s" \
  --monitor-max-polls "$monitor_max_polls" \
  --monitor-max-duration-s "$monitor_max_duration_s"

if [ "$auto_login" = "1" ]; then
  set -- "$@" --auto-login
else
  set -- "$@" --no-auto-login
fi

if [ "$status_cookie_compare" = "1" ]; then
  set -- "$@" --douyin-status-cookie-compare
else
  set -- "$@" --no-douyin-status-cookie-compare
fi

if [ "$monitor_record_on_live" = "1" ]; then
  set -- "$@" --monitor-record-on-live
else
  set -- "$@" --no-monitor-record-on-live
fi

if [ "$credential_id" != "-" ]; then
  set -- "$@" \
    --credential-id "$credential_id" \
    --state-dir /state/sessions \
    --key-file "/state/secrets/poc03-$platform.key"
fi

"$@"
