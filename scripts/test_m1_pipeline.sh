#!/bin/bash
# 只允许本机随机端口和全新临时卷。不会读取现有项目数据库地址。
set -euo pipefail
cd "$(dirname "$0")/../backend"
# 无参数才运行默认套件。先拒绝误拼或混用开关，再创建临时库。
invalid_pipeline_args() {
  echo "未知专项或参数数量错误。默认套件不带参数，Worker 专项单独传 --worker-resume、--worker-stream 或 --worker-window。" >&2
  exit 2
}
case "${1:-}" in
  "") [[ $# == 0 ]] || invalid_pipeline_args ;;
  --offline-transcript) [[ $# == 2 || $# == 3 ]] || invalid_pipeline_args ;;
  --local-playback) [[ $# == 3 ]] || invalid_pipeline_args ;;
  --worker-resume|--worker-stream|--worker-window|--audio-batches|--monitor-dispatch|--bili-replay|--archive-audio|--correction-isolation|--monitor-check|--live-recovery|--business-notices|\
  --idle-cost|--idle-history|--idle-runtime|--summary-requests|--glossary|\
  --prompt-workspace|--auxiliary-display|--system-budget|--next-live-text|\
  --container-restart|--auto-restart|--container-recreate|--capacity-check|\
  --volume-check|--concurrent-check|--soak-check|--storage-check|--task-scope|--recording-reclaim|--recording-closeout|--recording-deep-long|--recording-deep-hours|--recording-long|--recording-hours|--ai-progress|--progress-perf)
    [[ $# == 1 ]] || invalid_pipeline_args ;;
  *) invalid_pipeline_args ;;
esac
# libpq 的 hostaddr 和 service 可覆盖下方 PGHOST。临时测试不继承外部连接目标。
unset PGHOSTADDR PGSERVICE PGSERVICEFILE PGOPTIONS
export PATH="$PWD/.venv/bin:$PATH" PYTHONPATH="$PWD/src:$PWD/tests/integration"
db_args=(--pull=never --rm -d -p 127.0.0.1::5432)
db_storage=(--tmpfs /var/lib/postgresql/data)
local_docker=0
unset M004_ARCHIVE_IDLE
if [[ -z "${1:-}" || "$1" == --live-recovery ]]; then
  local_docker=1
fi
if [[ "${1:-}" == --bili-replay || "${1:-}" == --monitor-dispatch || "${1:-}" == --audio-batches || "${1:-}" == --worker-stream || "${1:-}" == --worker-window ]]; then
  # 独占匿名数据卷，随 --rm 容器释放。保留 PG 默认 WAL 同步。
  db_storage=(-v /var/lib/postgresql/data)
fi
if [[ "${1:-}" == --bili-replay || "${1:-}" == --monitor-dispatch || "${1:-}" == --audio-batches || "${1:-}" == --worker-resume || "${1:-}" == --worker-window || "${1:-}" == --worker-stream ||
    "${1:-}" == --archive-audio || "${1:-}" == --correction-isolation || "${1:-}" == --task-scope || "${1:-}" == --recording-reclaim || "${1:-}" == --recording-closeout || "${1:-}" == --recording-deep-long || "${1:-}" == --recording-deep-hours || "${1:-}" == --recording-long || "${1:-}" == --recording-hours || "${1:-}" == --ai-progress || "${1:-}" == --progress-perf ]]; then
  # 本专项只用本机临时库。禁止继承真实服务、测试选择器、凭据文件或外部 PG 选项。
  unset "${!FININTEL_@}" "${!PG@}" "${!M004_@}" "${!PYTEST_@}" LOCAL_TRANSCRIPT_SAMPLE
  export PGPASSFILE=/dev/null PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
  db_args+=(--cpus=1 --memory=512m)
  local_docker=1
fi
if [[ "$local_docker" == 1 ]]; then
  if [[ "${DOCKER_HOST:-unix://}" != unix://* ]] ||
    [[ "$(docker context inspect --format '{{.Endpoints.docker.Host}}')" != unix://* ]]; then
    echo "本专项仅允许本机 Docker 套接字" >&2
    exit 2
  fi
fi
image=$(awk '/image:/{print $2}' ../deploy/db/m002-test-compose.yaml)
POSTGRES_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(24))')
export POSTGRES_PASSWORD
container=$(docker run "${db_args[@]}" \
  "${db_storage[@]}" --tmpfs /run/secrets \
  -e POSTGRES_DB=finintel -e POSTGRES_PASSWORD \
  -v "$PWD/../deploy/db/10-bootstrap.sh:/docker-entrypoint-initdb.d/10-bootstrap.sh:ro" \
  "$image" bash -ec '
    for role in owner app collector backup; do
      printf "%s" "$POSTGRES_PASSWORD-$role" >"/run/secrets/db_$role"
    done
    exec docker-entrypoint.sh postgres')
trap 'docker stop "$container" >/dev/null' EXIT
port=$(docker port "$container" 5432/tcp | cut -d: -f2)
[[ "$port" =~ ^[0-9]+$ ]]
export PGHOST=127.0.0.1 PGPORT="$port" PGDATABASE=finintel PGUSER=finintel_owner
export PGPASSWORD="$POSTGRES_PASSWORD-owner"
for i in {1..40}; do
  if pg_isready -q; then break; fi
  sleep 1
done
psql -XAtc "SHOW server_version" | grep '^17\.'
export FININTEL_DATABASE_URL="postgresql+psycopg://finintel_owner@127.0.0.1:$port/finintel"
export FININTEL_MAINTENANCE_DSN="postgresql://finintel_owner@127.0.0.1:$port/finintel"
if [[ "${1:-}" == "--business-notices" ]]; then
  alembic upgrade m301_0002
  psql -X -v ON_ERROR_STOP=1 -c "INSERT INTO finintel.notifications
    (id,dedup_key,severity,title,body) VALUES
    (gen_random_uuid(),'prior-notice','warning','迁移前通知','合成记录')"
fi
alembic upgrade head
if [[ "${1:-}" == "--business-notices" ]]; then
  alembic downgrade m301_0002
  alembic upgrade head
  alembic check
  psql -XAtc "SELECT count(*) FROM finintel.notifications
    WHERE dedup_key='prior-notice' AND title='迁移前通知' AND read_at IS NULL" | grep -x 1
  psql -X -v ON_ERROR_STOP=1 -c "DELETE FROM finintel.notifications WHERE dedup_key='prior-notice'"
fi
python -m finintel.db.maintenance apply-queue-schema
python -m finintel.db.maintenance grant-runtime
python -m finintel.db.maintenance verify
if [[ -z "${1:-}" || "$1" == --live-recovery ]]; then
  # 仅克隆本次容器中尚无测试数据的模板。归档核验要求全库空闲，
  # 不得结束其他用例保留的直播或让验收绕过保护。
  docker exec -i "$container" psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 <<'SQL'
CREATE DATABASE m004_archive_idle TEMPLATE finintel;
REVOKE ALL ON DATABASE m004_archive_idle FROM PUBLIC;
GRANT CONNECT ON DATABASE m004_archive_idle TO finintel_app;
SQL
  export M004_ARCHIVE_IDLE=1
fi
if [[ "${1:-}" == "--monitor-check" || "${1:-}" == "--live-recovery" ]]; then
  M101_TEST_PORT="$port" python -m pytest -q --tb=short -m integration \
    tests/integration/test_collector_credentials.py::test_monitor_cooldown_rechecks_waiters_across_accounts \
    tests/integration/test_collector_credentials.py::test_monitor_cooldown_survives_unlink \
    tests/integration/test_collector_credentials.py::test_monitor_cooldown_overlapping_results
  if [[ "$1" == "--monitor-check" ]]; then exit 0; fi
fi
if [[ "${1:-}" == "--live-recovery" ]]; then
  # 专用角色测试需要刚创建的临时口令和随机端口。限定在本次测试进程。
  M101_TEST_PORT="$port" python -m pytest -q --tb=short -m integration \
    tests/integration/test_collector_credentials.py::test_session_lifecycle \
    tests/integration/test_collector_credentials.py::test_local_channel \
    tests/integration/test_collector_credentials.py::test_live_poll_renews_before_slow_query_and_can_confirm_end \
    tests/integration/test_collector_credentials.py::test_direct_transport_polls_live_and_offline_while_identity_is_unknown \
    tests/integration/test_collector_credentials.py::test_transient_poll_failure_persists_shared_fast_retry_and_respects_rate_limit \
    tests/integration/test_collector_credentials.py::test_verified_douyin_enter_discovers_live_before_uid_status \
    tests/integration/test_collector_credentials.py::test_authorization_recovery_gate
fi
if [[ "${1:-}" == "--business-notices" ]]; then
  temporary_owner_password="$PGPASSWORD"
fi
if [[ "${1:-}" == --recording-reclaim ]]; then
  M101_TEST_PORT="$port" python -m pytest -q --tb=short -m integration \
    tests/integration/test_collector_credentials.py::test_live_poll_renews_before_slow_query_and_can_confirm_end
fi
if [[ "${1:-}" == "--system-budget" ]]; then
  M101_TEST_PORT="$port" python -m pytest -q --tb=short -m integration \
    tests/integration/test_collector_credentials.py::test_runtime_interval_only_applies_to_idle_accounts \
    tests/integration/test_collector_credentials.py::test_transient_poll_failure_persists_shared_fast_retry_and_respects_rate_limit
fi
export PGUSER=finintel_app PGPASSWORD="$POSTGRES_PASSWORD-app"
unset POSTGRES_PASSWORD FININTEL_MAINTENANCE_DSN
export M004_APP_ASYNC_DSN="postgresql+psycopg://finintel_app@127.0.0.1:$port/finintel"
export M004_APP_SYNC_DSN="postgresql://finintel_app@127.0.0.1:$port/finintel"
export FININTEL_DATABASE_URL="$M004_APP_ASYNC_DSN" FININTEL_CONFIG_ROOT="$PWD/.."
if [[ "${1:-}" == --task-scope ]]; then
  python -m pytest -q --tb=short -m integration tests/integration/test_task_scope_pagination.py
  exit 0
fi
if [[ "${1:-}" == --archive-audio ]]; then
  PYTHONPATH="$PWD/tests:$PYTHONPATH" python -m pytest -q --tb=short -m integration \
    'tests/integration/test_recording_tail.py::test_deferred_spool_recovers_independently_closed_video[False-True-False]' \
    'tests/integration/test_recording_tail.py::test_deferred_spool_recovers_independently_closed_video[False-True-True]' \
    'tests/integration/test_recording_tail.py::test_deferred_spool_recovers_independently_closed_video[False-True-empty]' \
    tests/integration/test_archive_audio_pg.py \
    tests/integration/test_timeline.py::test_timeline_transaction_does_not_block_recording_heartbeat \
    tests/integration/test_recording_reconcile.py
  exit 0
fi
if [[ "${1:-}" == --progress-perf ]]; then
  M004_PROGRESS_PERF=1 python -m pytest -s -q --tb=short -m integration \
    tests/integration/test_progress_performance.py
  exit 0
fi
if [[ "${1:-}" == --correction-isolation ]]; then
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_correction_isolation.py \
    tests/integration/test_real_correction_pipeline.py \
    tests/integration/test_correction.py \
    tests/integration/test_correction_schedule.py \
    tests/integration/test_entity_bridge.py \
    tests/integration/test_entity_revision.py
  exit 0
fi
if [[ "${1:-}" == --ai-progress ]]; then
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_task_delivery_pg.py \
    tests/integration/test_task_slice.py \
    tests/integration/test_live_progress_reuse_pg.py \
    tests/integration/test_processing_snapshot.py \
    tests/integration/test_live_delivery_progress.py \
    tests/integration/test_coverage_db.py
  exit 0
fi
if [[ "${1:-}" == --recording-closeout || "${1:-}" == --recording-deep-long || "${1:-}" == --recording-deep-hours || "${1:-}" == --recording-long || "${1:-}" == --recording-hours || "${1:-}" == --recording-reclaim ]]; then
  M004_TEMP_CONTAINER="$container" M101_TEST_PORT="$port" PYTHONPATH="$PYTHONPATH:$PWD/../scripts:$PWD/tests" \
    python -B ../scripts/check_recording_long.py "$1"
  exit 0
fi
if [[ "${1:-}" == --bili-replay || "${1:-}" == --monitor-dispatch || "${1:-}" == --audio-batches || "${1:-}" == --worker-resume || "${1:-}" == --worker-window || "${1:-}" == --worker-stream ]]; then
  # 积压快照和调度翻页需要空库。随后是消费整个队列的故障注入，最后按任务隔离。
  M004_EVIDENCE_DIR=$(mktemp -d "${TMPDIR:-/tmp}/finintel-worker-resume.XXXXXXXX")
  export M004_EVIDENCE_DIR FININTEL_MEDIA_DIR="$M004_EVIDENCE_DIR/media"
  mkdir "$FININTEL_MEDIA_DIR"
  echo "$1 隔离报告 $M004_EVIDENCE_DIR/results.xml"
  if [[ "$1" == --bili-replay ]]; then
    export PYTHONPATH="$PWD/tests:$PYTHONPATH"
    worker_cases=(tests/integration/bili_replay_pg.py)
  elif [[ "$1" == --monitor-dispatch ]]; then
    export PYTHONPATH="$PWD/tests:$PYTHONPATH"
    worker_cases=(tests/integration/monitor_dispatch_pg.py)
  elif [[ "$1" == --audio-batches ]]; then
    export PYTHONPATH="$PWD/../scripts:$PWD/tests:$PYTHONPATH"
    worker_cases=(tests/integration/audio_batches_pg.py)
  elif [[ "$1" == --worker-window ]]; then
    worker_cases=(tests/integration/worker_window_pg.py)
  elif [[ "$1" == --worker-stream ]]; then
    worker_cases=(tests/integration/test_worker_stream_pg.py)
  else
    worker_cases=(
      tests/integration/test_worker_backlog_pg.py
      tests/integration/test_worker_catchup_pg.py
      tests/integration/test_runtime_integration.py::test_outbox_crash_windows_and_lost_job_reconciliation
      tests/integration/test_runtime_integration.py::test_worker_sigkill_lease_recovery_requeues_only_safe_work
      tests/integration/test_runtime_integration.py::test_lease_recovery_fences_old_results_and_holds_unknown_side_effects
      tests/integration/test_worker_dispatch_recovery_pg.py
      tests/integration/test_worker_terminal_fence.py
      tests/integration/test_worker_manifest_gap.py
      tests/integration/test_worker_resume.py
      tests/integration/test_asr_checkpoint.py
      tests/integration/test_asr_lost.py
      tests/integration/test_asr_persistence.py
      tests/integration/test_asr_reschedule.py
      tests/integration/test_analysis_pipeline.py::test_three_summary_tasks
      tests/integration/test_analysis_pipeline.py::test_unknown_analysis_stops_resend
    )
  fi
  python -m pytest -v -p no:cacheprovider --tb=short -m integration \
    --basetemp="$M004_EVIDENCE_DIR/pytest" --junitxml="$M004_EVIDENCE_DIR/results.xml" \
    "${worker_cases[@]}"
  python - "$M004_EVIDENCE_DIR/results.xml" "$1" <<'PY'
import sys
from xml.etree import ElementTree

cases = ElementTree.parse(sys.argv[1]).findall(".//testcase")
if not cases or any(case.find(tag) is not None for case in cases for tag in ("skipped", "failure", "error")):
    sys.exit("隔离回归没有执行或存在未通过项，请核对测试报告")
# 标记误删可能使整组用例被 -m 静默排除，pytest 仍可退出 0。
expected = {
    "test_worker_backlog_pg": {"test_retry_time_agrees_with_scheduler_after_restart"},
    "test_asr_persistence": {"test_persist_asr[rate_limited]", "test_persist_asr[unknown_after_send]"},
    "test_asr_lost": {"test_manual_retry_requires_text_evidence_on_same_task_and_ledger"},
    "test_asr_reschedule": {"test_reschedule"},
    "test_worker_resume": {
        f"test_worker_resume[{cut}]" for cut in ("claimed", "before_settle", "before_publish")
    },
    "test_worker_dispatch_recovery_pg": {
        "test_healthy_prefix_orphan_jobs_and_late_claim",
        "test_recheck_after_selection_and_atomic_rollback",
        "test_prior_costs_and_active_attempts_do_not_block_next_page",
        "test_lease_recovery_rechecks_generation_and_expiry",
        "test_busy_expired_lease_does_not_block_next_account",
    },
}
if sys.argv[2] == "--bili-replay":
    expected = {"bili_replay_pg": {
        "test_full_pages_and_known_bv",
        *(f"test_view_to_checkpoint[{case}]" for case in (
            "added", "truncated", "stale", "expired", "denied", "limited",
        )),
        *(f"test_atomic_registration[{step}]" for step in ("version", "outbox", "receipt", "cursor", "ack")),
        *(f"test_concurrent_refresh[{mode}]" for mode in ("same", "stale")),
        *(f"test_media_reversion[{config}]" for config in ("fixture", "changed")),
    }}
elif sys.argv[2] == "--monitor-dispatch":
    expected = {
        "monitor_dispatch_pg": {
            *(f"test_joint_cooldown[{platform}-{source}]" for source in ("live", "publication")
              for platform in ("bilibili", "douyin")),
            *(f"test_joint_media[{platform}-{stage}]"
              for stage in ("prefetch", "reconnect", "hls_paused", "prefetch_429")
              for platform in ("bilibili", "douyin")),
            "test_authorization_binding_and_switches",
            "test_late_limit_after_unlink",
            "test_no_header_retains_later_wait",
        },
    }
elif sys.argv[2] == "--audio-batches":
    expected = {"audio_batches_pg": {
        f"test_same_audio_requests[{name}-{mode}]"
        for name in ("five", "wait24", "wait25") for mode in ("all", "stream")
    }}
elif sys.argv[2] == "--worker-window":
    expected = {"worker_window_pg": {"test_sustained_overload_then_catch_up"}}
elif sys.argv[2] == "--worker-stream":
    expected = {"test_worker_stream_pg": {
        "test_three_waves_complete_old_and_new",
        "test_overload_preserves_progress_and_drains_after_input_stops",
        "test_process_exit_preserves_mixed_asr_costs",
        "test_drain_renews_business_lease_and_leaves_next_job",
    }}
for module, names in expected.items():
    executed = {
        case.get("name") for case in cases if case.get("classname", "").split(".")[-1] == module
    }
    if missing := names - executed:
        sys.exit(f"{module} 缺少必验场景 {sorted(missing)}")
PY
  exit 0
fi
if [[ "${1:-}" == "--idle-cost" ]]; then
  export M004_EVIDENCE_DIR
  M004_EVIDENCE_DIR=$(mktemp -d)
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_reading_layout_pipeline.py \
    tests/integration/test_summary_handoff_pg.py
  exit 0
fi
if [[ "${1:-}" == "--idle-history" ]]; then
  export M004_EVIDENCE_DIR
  M004_EVIDENCE_DIR=$(mktemp -d)
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_idle_history.py \
    tests/integration/test_live_retirement_admission.py \
    tests/integration/test_live_pipeline.py \
    tests/integration/test_live_closeout.py \
    tests/integration/test_real_correction_pipeline.py
  exit 0
fi
if [[ "${1:-}" == "--idle-runtime" ]]; then
  export M004_EVIDENCE_DIR
  M004_EVIDENCE_DIR=$(mktemp -d)
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_live_delete_media.py \
    tests/integration/test_live_retirement_admission.py \
    tests/integration/test_retired_recording_recovery.py \
    tests/integration/test_asr_holds.py \
    tests/integration/test_report_schedule.py \
    tests/integration/test_report_index.py \
    tests/integration/test_summary_handoff_pg.py \
    tests/integration/test_runtime_integration.py::test_http_api_sse_replay_disconnect_prune_and_epoch_reset
  exit 0
fi
if [[ "${1:-}" == "--business-notices" ]]; then
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_notices.py \
    tests/integration/test_notice_live_pg.py \
    tests/integration/test_tail_note.py \
    tests/integration/test_notice_pipeline.py \
    tests/integration/test_notice_editorial.py \
    tests/integration/test_external_service_admin.py
  export PGUSER=finintel_owner
  export PGPASSWORD="$temporary_owner_password"
  export FININTEL_DATABASE_URL="postgresql+psycopg://finintel_owner@127.0.0.1:$port/finintel"
  if alembic downgrade m301_0002 2>/dev/null; then
    echo "有通知证据时降级未被阻止" >&2
    exit 1
  fi
  psql -XAtc "SELECT version_num='m109_0001' FROM finintel.alembic_version" | grep -x t
  exit 0
fi
# 使用完整模块，避免分段、分页或人工重算新增用例被旧的单节点清单遗漏。
live_analysis=(
  tests/integration/test_real_correction_pipeline.py
  tests/integration/test_reading_layout_pipeline.py
  tests/integration/test_analysis_pipeline.py
  tests/integration/test_whole_session_workflow.py
)
if [[ "${1:-}" == "--summary-requests" ]]; then
  python -m pytest -q --tb=short -m integration \
    "${live_analysis[@]}" \
    tests/integration/test_transcript_final.py \
    tests/integration/test_live_closeout.py \
    tests/integration/test_task_result_context.py \
    tests/integration/test_coverage_db.py \
    tests/integration/test_summary_handoff_pg.py
  exit 0
fi
if [[ "${1:-}" == "--live-recovery" ]]; then
  python -m pytest -q --tb=short -m integration \
    "${live_analysis[@]}" \
    tests/integration/test_live_delete_media.py \
    tests/integration/test_live_retirement_admission.py \
    tests/integration/test_retired_recording_recovery.py \
    tests/integration/test_pause_dispatch.py \
    tests/integration/test_playback.py::test_live_window \
    tests/integration/test_timeline.py \
    tests/integration/test_recording_reconcile.py \
    tests/integration/test_recording_tail.py::test_deferred_spool_recovers_independently_closed_video \
    tests/integration/test_coverage_db.py \
    tests/integration/test_transcript_final.py \
    tests/integration/test_live_closeout.py \
    tests/integration/test_task_result_context.py \
    tests/integration/test_bili_monitor.py \
    tests/integration/test_auto_record.py
  exit 0
fi
if [[ "${1:-}" == "--glossary" ]]; then
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_real_correction_pipeline.py::test_real_correction_pipeline \
    tests/integration/test_glossary_management.py
  exit 0
fi
if [[ "${1:-}" == "--prompt-workspace" ]]; then
  export M301_PROMPT_TEST_DSN="$M004_APP_ASYNC_DSN"
  export M006_APP_ASYNC_DSN="$M004_APP_ASYNC_DSN" M006_APP_SYNC_DSN="$M004_APP_SYNC_DSN"
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_prompt_admin.py \
    tests/integration/test_prompt_review.py \
    tests/integration/test_ai_runtime_integration.py::test_prompt_seed_upgrade_preserves_user_edits_publish_rollback_and_diff
  exit 0
fi
if [[ "${1:-}" == "--auxiliary-display" ]]; then
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_task_result_context.py \
    tests/integration/test_partial_report.py \
    tests/integration/test_report_index.py \
    tests/test_auxiliary_task_display.py
  exit 0
fi
if [[ "${1:-}" == "--offline-transcript" ]]; then
  test -s "${2:?请传入本机授权样本的绝对路径}"
  LOCAL_TRANSCRIPT_OUTPUT="${3:-}" LOCAL_TRANSCRIPT_SAMPLE="$2" python -m pytest -q -s --tb=line -m integration tests/integration/test_local_transcript.py
  exit 0
fi
if [[ "${1:-}" == "--system-budget" ]]; then
  python -m pytest -q --tb=short -m integration tests/integration/test_external_service_admin.py tests/integration/test_system_settings.py
  exit 0
fi
if [[ "${1:-}" == "--next-live-text" ]]; then
  export M301_PROMPT_TEST_DSN="$M004_APP_ASYNC_DSN"
  python -m pytest -q --tb=short -m integration \
    tests/integration/test_prompt_admin.py \
    tests/integration/test_transcript_final.py \
    tests/integration/test_timeline_trigger.py \
    tests/integration/test_timeline.py \
    tests/integration/test_live_pipeline.py::test_closed_archived_pilot_can_correct_but_cannot_resume_asr \
    tests/integration/test_live_pipeline.py::test_next_asr_pipeline \
    "${live_analysis[@]}"
  exit 0
fi
# 仅故障注入到刚创建的测试容器，复用临时 PG 的网络命名空间和一次性账号。
entry=
capacity=32m
case "${1:-}" in
  --container-restart|--auto-restart) entry=container_restart.py ;;
  --container-recreate) entry=container_restart.py ;;
  --capacity-check|--volume-check) entry=container_capacity.py ;;
  --concurrent-check) entry=container_concurrent.py; capacity=128m ;;
  --soak-check) entry=container_concurrent.py; capacity=1024m ;;
  --storage-check) entry=container_storage.py ;;
esac
if [[ -n "$entry" ]]; then
  test "$#" -eq 1
  mount_args=(--tmpfs /pressure:rw,noexec,nosuid,size=$capacity,mode=1777)
  root_env=(-e M102_ROOT=)
  recovery_dir=
  if [[ "$1" == --container-recreate ]]; then
    recovery_dir=$(mktemp -d "${TMPDIR:-/tmp}/finintel-m102-recreate.XXXXXX")
    chmod 0777 "$recovery_dir"
    mount_args=(--mount "type=bind,src=$recovery_dir,dst=/pressure")
    root_env=(-e M102_ROOT=/pressure/recovery)
  fi
  export M102_TEMP_DSN="postgresql+psycopg://finintel_app@127.0.0.1:5432/finintel"
  runner=$(docker create --pull=never --network "container:$container" --cap-drop ALL \
    --user "$(id -u):$(id -g)" \
    --security-opt=no-new-privileges -e M102_TEMP_DSN -e PGPASSWORD -e PYTHONDONTWRITEBYTECODE=1 \
    -e M102_CASE="$1" -e FININTEL_MEDIA_DIR=/pressure \
    "${root_env[@]}" \
    -e PYTHONPATH=/app/src:/case -v "$PWD/src:/app/src:ro" -v "$PWD/tests/integration:/case:ro" \
    "${mount_args[@]}" \
    --entrypoint python "finintel-collector:${FININTEL_IMAGE_TAG:-linux-arm64}" "/case/$entry")
  trap 'docker rm -f "$runner" >/dev/null 2>&1 || true; docker stop "$container" >/dev/null; if [[ -n "$recovery_dir" ]]; then rm -r -- "$recovery_dir"; fi' EXIT
  docker start "$runner" >/dev/null
  if [[ "$entry" != container_restart.py ]]; then
    result=$(docker wait "$runner")
    docker logs "$runner"
    test "$result" = 0
    exit 0
  fi
  for i in {1..45}; do
    if docker logs "$runner" 2>&1 | grep -qx READY; then break; fi
    [[ "$(docker inspect --format '{{.State.Running}}' "$runner")" == true ]] || break
    sleep 1
  done
  docker logs "$runner"
  docker logs "$runner" 2>&1 | grep -qx READY
  docker kill --signal KILL "$runner" >/dev/null
  test "$(docker wait "$runner")" = 137
  if [[ "$1" == --container-recreate ]]; then
    docker rm -f "$runner" >/dev/null
    runner=$(docker create --pull=never --network "container:$container" --cap-drop ALL \
      --user "$(id -u):$(id -g)" \
      --security-opt=no-new-privileges -e M102_TEMP_DSN -e PGPASSWORD -e PYTHONDONTWRITEBYTECODE=1 \
      -e M102_CASE="$1" -e FININTEL_MEDIA_DIR=/pressure "${root_env[@]}" \
      -e PYTHONPATH=/app/src:/case -v "$PWD/src:/app/src:ro" -v "$PWD/tests/integration:/case:ro" \
      "${mount_args[@]}" \
      --entrypoint python "finintel-collector:${FININTEL_IMAGE_TAG:-linux-arm64}" "/case/$entry")
    docker start "$runner" >/dev/null
  else
    docker start "$runner" >/dev/null
  fi
  result=$(docker wait "$runner")
  docker logs "$runner"
  test "$result" = 0
  docker logs "$runner" 2>&1 | grep -q '^PASS:'
  exit 0
fi
# 显式选择本地授权录像，复用一次性数据库。默认回归不读取用户文件。
if [[ "${1:-}" == "--local-playback" ]]; then
  test "$#" -eq 3
  uv run --offline --frozen --isolated --extra browser python \
    ../apps/web/scripts/check_local_playback.py "$2" "$3"
  exit 0
fi
python -m pytest -q --tb=short -m integration \
  tests/integration/test_live_pipeline.py \
  tests/integration/test_pause_dispatch.py \
  tests/integration/test_asr_persistence.py \
  tests/integration/test_timeline.py \
  tests/integration/test_correction.py \
  tests/integration/test_task_result_context.py \
  tests/integration/test_recording_reconcile.py \
  tests/integration/test_asr_holds.py \
  tests/integration/test_failed_asr_recovery.py \
  tests/integration/test_live_retry_scheduler.py \
  tests/integration/test_timeline_trigger.py \
  tests/integration/test_recording_crash.py \
  tests/integration/test_timeline_windows.py \
  tests/integration/test_asr_reschedule.py \
  tests/integration/test_recording_tail.py \
  tests/integration/test_asr_lost.py \
  tests/integration/test_coverage_db.py \
  tests/integration/test_partial_report.py \
  tests/integration/test_recording_diagnostics.py \
  tests/integration/test_asr_checkpoint.py \
  tests/integration/test_report_schedule.py \
  tests/integration/test_asr_review.py \
  tests/integration/test_report_index.py \
  tests/integration/test_asr_evidence.py \
  tests/integration/test_report_trace.py \
  tests/integration/test_live_closeout.py \
  tests/integration/test_video_mapping.py \
  tests/integration/test_playback.py \
  tests/integration/test_bili_monitor.py \
  tests/integration/test_correction_schedule.py \
  "${live_analysis[@]}" \
  tests/integration/test_entity_bridge.py \
  tests/integration/test_manual_recording_stop.py \
  tests/integration/test_input_reservation_pg.py \
  tests/integration/test_auto_record.py \
  tests/integration/test_flv_transport.py \
  tests/integration/test_bili_start.py \
  tests/integration/test_entity_revision.py \
  tests/integration/test_live_retirement_admission.py \
  tests/integration/test_retired_recording_recovery.py \
  tests/integration/test_live_delete_media.py
