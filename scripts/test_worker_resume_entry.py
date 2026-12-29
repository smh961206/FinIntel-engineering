"""用本地命令替身核对 --worker-resume 的隔离和失败行为，不启动 Docker。"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = {
    "bili_replay_pg": [
        "test_full_pages_and_known_bv",
        *(
            f"test_view_to_checkpoint[{case}]"
            for case in (
                "added",
                "truncated",
                "stale",
                "expired",
                "denied",
                "limited",
            )
        ),
        *(
            f"test_atomic_registration[{step}]"
            for step in ("version", "outbox", "receipt", "cursor", "ack")
        ),
        *(f"test_concurrent_refresh[{mode}]" for mode in ("same", "stale")),
        *(f"test_media_reversion[{config}]" for config in ("fixture", "changed")),
    ],
    "monitor_dispatch_pg": [
        *(
            f"test_joint_media[{platform}-{stage}]"
            for stage in ("prefetch", "reconnect", "hls_paused", "prefetch_429")
            for platform in ("bilibili", "douyin")
        ),
        *(
            f"test_joint_cooldown[{platform}-{source}]"
            for source in ("live", "publication")
            for platform in ("bilibili", "douyin")
        ),
        "test_authorization_binding_and_switches",
        "test_late_limit_after_unlink",
        "test_no_header_retains_later_wait",
    ],
    "test_worker_backlog_pg": ["test_retry_time_agrees_with_scheduler_after_restart"],
    "test_asr_persistence": [
        "test_persist_asr[rate_limited]",
        "test_persist_asr[unknown_after_send]",
    ],
    "test_asr_lost": ["test_manual_retry_requires_text_evidence_on_same_task_and_ledger"],
    "test_asr_reschedule": ["test_reschedule"],
    "audio_batches_pg": [
        f"test_same_audio_requests[{name}-{mode}]"
        for name in ("five", "wait24", "wait25")
        for mode in ("all", "stream")
    ],
    "worker_window_pg": ["test_sustained_overload_then_catch_up"],
    "test_worker_stream_pg": [
        "test_three_waves_complete_old_and_new",
        "test_overload_preserves_progress_and_drains_after_input_stops",
        "test_process_exit_preserves_mixed_asr_costs",
        "test_drain_renews_business_lease_and_leaves_next_job",
    ],
    "test_worker_resume": [
        "test_worker_resume[claimed]",
        "test_worker_resume[before_settle]",
        "test_worker_resume[before_publish]",
    ],
    "test_worker_dispatch_recovery_pg": [
        "test_healthy_prefix_orphan_jobs_and_late_claim",
        "test_recheck_after_selection_and_atomic_rollback",
        "test_prior_costs_and_active_attempts_do_not_block_next_page",
        "test_lease_recovery_rechecks_generation_and_expiry",
        "test_busy_expired_lease_does_not_block_next_account",
    ],
}


def run_entry(tmp: Path, *args: str, **settings: str) -> subprocess.CompletedProcess[str]:
    for name in ("scripts/test_m1_pipeline.sh", "deploy/db/m002-test-compose.yaml"):
        (tmp / name).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / name, tmp / name)
    tools = tmp / "backend/.venv/bin"
    tools.mkdir(parents=True)
    stub = tools / "stub"
    stub.write_text(
        r"""#!/bin/bash
set -eu
case "${0##*/}" in
  docker)
    echo "$*" >> "$TMPDIR/docker.log"
    case "$1" in
      context) echo "${ENDPOINT:-unix:///fixture}" ;;
      run) echo fixture-container ;;
      port) echo 127.0.0.1:54567 ;;
      stop) test "$2" = fixture-container ;;
      *) exit 60 ;;
    esac ;;
  psql) echo 17.12 ;;
  python)
    case "$1" in
      -c) [[ -z "${CHECK_ARGS_ONLY-}" ]] || exit 67; echo fixture ;;
      -) exec "$INTERPRETER" "$@" ;;
      -m)
        if [[ "$2" == pytest ]]; then
          test "$PGUSER" = finintel_app
          test "$PGPASSFILE" = /dev/null
          test "$M004_APP_SYNC_DSN" = postgresql://finintel_app@127.0.0.1:54567/finintel
          test "$FININTEL_DATABASE_URL" = "$M004_APP_ASYNC_DSN"
          test "$FININTEL_MEDIA_DIR" = "$M004_EVIDENCE_DIR/media"
          test -z "${PGHOSTADDR-}${PGSERVICE-}${FININTEL_MAINTENANCE_DSN-}${PYTEST_ADDOPTS-}"
          echo "$*" >> "$TMPDIR/pytest.log"
          echo "<testsuite>$REPORTED<testcase>${RESULT-}</testcase></testsuite>" \
            > "$M004_EVIDENCE_DIR/results.xml"
          exit "${STUB_STATUS:-0}"
        fi ;;
    esac ;;
  pg_isready|alembic) exit 0 ;;
  *) exit 61 ;;
esac
"""
    )
    stub.chmod(0o700)
    for name in ("docker", "pg_isready", "psql", "alembic", "python"):
        (tools / name).symlink_to(stub)
    return subprocess.run(
        ["/bin/bash", "scripts/test_m1_pipeline.sh", *args],
        cwd=tmp,
        env={
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(tmp),
            "INTERPRETER": sys.executable,
            "REPORTED": "".join(
                f'<testcase classname="tests.integration.{module}" name="{case}"/>'
                for module, cases in SCENARIOS.items()
                for case in cases
                if case != settings.get("OMIT")
            ),
            "PGHOSTADDR": "192.0.2.1",
            "PGSERVICE": "unused",
            "FININTEL_DATABASE_URL": "unused",
            "FININTEL_MEDIA_DIR": "unused",
            "PYTEST_ADDOPTS": "--collect-only",
            **settings,
        },
        capture_output=True,
        text=True,
        timeout=8,
    )


@pytest.mark.parametrize(
    "args",
    [
        ("--worker-resume", "--extra"),
        ("--audio-batches", "--extra"),
        ("--worker-resum",),
        ("--misspelled",),
        ("--live-recovery", "--worker-resume"),
        ("--local-playback",),
        ("--offline-transcript",),
        ("",),
    ],
)
def test_invalid_mode_stops_before_docker(tmp_path: Path, args: tuple[str, ...]) -> None:
    assert run_entry(tmp_path, *args).returncode == 2
    assert not (tmp_path / "docker.log").exists()


@pytest.mark.parametrize(
    "command",
    [
        "",
        "--offline-transcript sample",
        "--offline-transcript sample output",
        "--local-playback sample output",
        "--monitor-check",
        "--live-recovery",
        "--business-notices",
        "--idle-cost",
        "--idle-history",
        "--idle-runtime",
        "--summary-requests",
        "--glossary",
        "--prompt-workspace",
        "--auxiliary-display",
        "--system-budget",
        "--next-live-text",
        "--container-restart",
        "--auto-restart",
        "--container-recreate",
        "--capacity-check",
        "--volume-check",
        "--concurrent-check",
        "--soak-check",
        "--storage-check",
    ],
)
def test_existing_modes_are_still_accepted(tmp_path: Path, command: str) -> None:
    result = run_entry(tmp_path, *command.split(), CHECK_ARGS_ONLY="1")
    assert result.returncode == 67
    log = tmp_path / "docker.log"
    if command in ("", "--live-recovery"):
        assert log.read_text().splitlines() == [
            "context inspect --format {{.Endpoints.docker.Host}}"
        ]
    else:
        assert not log.exists()


@pytest.mark.parametrize(
    "mode",
    [
        "--worker-resume",
        "--worker-stream",
        "--worker-window",
        "--audio-batches",
        "--monitor-dispatch",
        "--bili-replay",
        "",
        "--live-recovery",
    ],
)
@pytest.mark.parametrize("key", ["DOCKER_HOST", "ENDPOINT"])
def test_remote_docker_is_rejected(tmp_path: Path, key: str, mode: str) -> None:
    result = run_entry(tmp_path, *mode.split(), **{key: "tcp://192.0.2.1"})
    assert result.returncode == 2
    log = tmp_path / "docker.log"
    assert not log.exists() or "run " not in log.read_text()


@pytest.mark.parametrize(
    ("settings", "code"),
    [
        ({}, 0),
        ({"RESULT": "<skipped/>"}, 1),
        ({"STUB_STATUS": "5"}, 5),
        ({"OMIT": "test_worker_resume[before_settle]"}, 1),
        ({"OMIT": "test_persist_asr[rate_limited]"}, 1),
        ({"OMIT": "test_persist_asr[unknown_after_send]"}, 1),
        ({"OMIT": "test_manual_retry_requires_text_evidence_on_same_task_and_ledger"}, 1),
        ({"OMIT": "test_reschedule"}, 1),
        ({"OMIT": "test_retry_time_agrees_with_scheduler_after_restart"}, 1),
        ({"OMIT": "test_recheck_after_selection_and_atomic_rollback"}, 1),
    ],
)
def test_isolated_selection_and_teardown(
    tmp_path: Path, settings: dict[str, str], code: int
) -> None:
    result = run_entry(tmp_path, "--worker-resume", **settings)
    assert result.returncode == code, result.stderr
    if "OMIT" in settings:
        assert settings["OMIT"] in result.stderr
    calls = (tmp_path / "docker.log").read_text()
    assert "--pull=never --rm -d -p 127.0.0.1::5432" in calls
    assert "--tmpfs /var/lib/postgresql/data" in calls
    assert calls.endswith("stop fixture-container\n")
    (suite,) = (tmp_path / "pytest.log").read_text().splitlines()
    assert "test_asr_checkpoint.py" in suite
    assert "test_asr_lost.py" in suite
    assert "test_asr_persistence.py" in suite
    assert "test_asr_reschedule.py" in suite
    assert "test_worker_sigkill_lease_recovery" in suite
    assert "test_worker_resume.py" in suite
    assert "test_worker_dispatch_recovery_pg.py" in suite
    assert "test_worker_terminal_fence.py" in suite
    assert "test_worker_manifest_gap.py" in suite
    assert suite.index("test_worker_backlog_pg.py") < suite.index("test_worker_catchup_pg.py")
    assert suite.index("test_worker_catchup_pg.py") < suite.index("test_runtime_integration.py")
    assert "test_three_summary_tasks" in suite
    assert "test_local_transcript" not in suite
    assert "test_collector_credentials" not in suite


@pytest.mark.parametrize(
    ("mode", "module", "missing"),
    [
        (mode, module, case)
        for mode, module in (
            ("--worker-stream", "test_worker_stream_pg"),
            ("--worker-window", "worker_window_pg"),
            ("--audio-batches", "audio_batches_pg"),
            ("--monitor-dispatch", "monitor_dispatch_pg"),
            ("--bili-replay", "bili_replay_pg"),
        )
        for case in ("", *SCENARIOS[module])
    ],
)
def test_disk_stream_selection(tmp_path: Path, mode: str, module: str, missing: str) -> None:
    result = run_entry(tmp_path, mode, OMIT=missing)
    assert result.returncode == int(bool(missing)), result.stderr
    assert missing in result.stderr
    calls = (tmp_path / "docker.log").read_text()
    assert "--pull=never --rm -d -p 127.0.0.1::5432" in calls
    assert "--cpus=1 --memory=512m -v /var/lib/postgresql/data" in calls
    assert calls.endswith("stop fixture-container\n")
    suite = (tmp_path / "pytest.log").read_text()
    assert suite.count("tests/integration/") == 1
    assert f"tests/integration/{module}.py" in suite
