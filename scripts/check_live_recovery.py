"""FinIntel 只读检查。默认按录制器检查，--service 指定单项部署范围。绝不执行部署。"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "finintel-demo"
KINDS = {"直播会话", "直播监控", "录制运行", "录制租约"}
PLATFORMS = {"douyin", "bilibili"}
OTHER_SERVICES = {
    "web",
    "api",
    "worker",
    "batch-worker-1",
    "batch-worker-2",
    "scheduler",
    "db",
    "auth-egress",
}

# 四类对象一律保护录制器。名称和平台仅用于报告，关联信息缺失时也不能漏掉在途对象。
OBJECTS = """
WITH active AS (
    SELECT account_id, '直播会话' AS kind
      FROM finintel.live_sessions WHERE state IN ('ACTIVE','SUSPECT_END','FINALIZING')
    UNION ALL
    SELECT account_id, '直播监控'
      FROM finintel.monitor_cursors
     WHERE kind='live' AND (state IN ('LIVE','UNKNOWN') OR cursor_data->>'last_known'='LIVE')
    UNION ALL
    SELECT s.account_id, '录制运行'
      FROM finintel.recording_runs r LEFT JOIN finintel.live_sessions s ON r.session_id=s.id
     WHERE r.ended_at IS NULL
    UNION ALL
    SELECT account_id, '录制租约'
      FROM finintel.recording_leases WHERE expires_at > clock_timestamp()
)
SELECT c.name, a.platform, x.kind
  FROM active x LEFT JOIN finintel.platform_accounts a ON a.id=x.account_id
  LEFT JOIN finintel.creators c ON c.id=a.creator_id
"""
CHECK = f"""
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='500ms';
SET LOCAL statement_timeout='4s';
SELECT json_build_object('time', clock_timestamp(), 'objects',
    COALESCE(json_agg(item), '[]'::json)) FROM ({OBJECTS}) item;
COMMIT;
"""


def docker(*args: str, query: str | None = None) -> str:
    return subprocess.run(
        ["docker", *args],
        input=query,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()


def target() -> str:
    if os.environ.get("DOCKER_HOST") or not docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    ).startswith("unix://"):
        raise ValueError("无法确认本地 Docker 上下文")
    result = docker(
        "ps",
        "--filter",
        f"label=com.docker.compose.project={PROJECT}",
        "--filter",
        "status=running",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.service"}}',
    )
    rows = [line.split() for line in result.splitlines()]
    for service in ("db", "collector"):
        if sum(name == service for _, name in rows) != 1:
            raise ValueError("无法定位唯一数据库和采集器")
    db = next(key for key, name in rows if name == "db")
    if not re.fullmatch("[0-9a-f]{12,64}", db):
        raise ValueError("容器标识无效")
    return db


def inspect_recording(report: IO[str] | None = None) -> bool:
    snapshot = json.loads(
        docker(
            "exec",
            "-i",
            target(),
            "psql",
            "-XwAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "finintel",
            query=CHECK,
        )
    )
    rows = snapshot["objects"]
    if not isinstance(rows, list) or not snapshot["time"]:
        raise ValueError("缺少快照")
    print(f"{PROJECT} 录制保护检查 {snapshot['time']}", flush=True)
    for row in rows:
        if (
            row["kind"] not in KINDS
            or row["platform"] not in PLATFORMS
            or not row["name"]
        ):
            raise ValueError("保护对象信息不完整")
        name = json.dumps(row["name"], ensure_ascii=False)
        print("保护", name, row["platform"], row["kind"], flush=True)
    if not rows:
        print("无受保护对象。", flush=True)
    if report is not None:
        print(
            "录制保护检查",
            snapshot["time"],
            "受保护",
            len(rows),
            file=report,
            flush=True,
        )
    return not rows


def evidence(line: str) -> str | None:
    """只摘取固定的测试标识、统计与代码位置，不保存异常正文、参数、请求或 SQL。"""
    match = re.match(
        r"^(?:FAILED|ERROR) (?:backend/)?tests/[\w/]+\.py::[\w:]+"
        r"|^(?:tests/|src/finintel/)[\w/]+\.py:\d+"
        r"|^E +[\w.]+(?:Error|Exception)(?=:|$)"
        r"|^\d+ (?:failed|passed|skipped|errors?)"
        r"(?:, \d+ (?:failed|passed|skipped|errors?|warnings?))*"
        r"|^(?:通过|失败) [a-z_]+"
        r"|^本次界面验收目录 /[\w./-]+/finintel-ui\.[A-Za-z0-9]+$",
        line.strip(),
    )
    return match[0] if match else None


def run_suite(command: list[str], report: IO[str]) -> int:
    label = command[1] if command[0] == "bash" else "本机通道测试"
    print("执行", *command, flush=True)
    print(label, file=report, flush=True)
    with subprocess.Popen(
        command,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            if item := evidence(line):
                print(item, file=report, flush=True)
    code = process.returncode
    print(label, "退出码", code, file=report, flush=True)
    print(label, "退出码", code, flush=True)
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--service",
        choices=["collector", *sorted(OTHER_SERVICES)],
        action="append",
        help="仅检查一个服务。非 collector 仅限已确认可独立切换且不会打断录制的操作。",
    )
    parser.add_argument(
        "--affects-collector",
        action="store_true",
        help="目标可能间接打断录制或影响不明，按 collector 严格检查。",
    )
    scope.add_argument(
        "--verify", action="store_true", help="通过检查后运行本机隔离验收"
    )
    args = parser.parse_args()
    if args.service and len(args.service) != 1:
        parser.error("每次只能检查一个服务，混合发布请逐个检查")
    service = args.service[0] if args.service else "collector"
    if args.affects_collector:
        service = "collector"
    steps = (
        [
            ["bash", "scripts/test_m1_pipeline.sh", "--live-recovery"],
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=short",
                "backend/tests/integration/test_flv_transport.py",
                "backend/tests/test_recording_prefix.py",
                "backend/tests/test_recording_read.py",
                "backend/tests/test_recording_supervisor.py::test_lease_update_rechecks_fence_once_after_transaction_abort",
                "backend/tests/test_recording_supervisor.py::test_lease_does_not_replay_uncertain_cancelled_or_forbidden_write",
                "backend/tests/test_auto_capture.py::test_database_wait_reconnect_requires_verified_video_and_same_identity",
                "backend/tests/test_task_context.py",
                "backend/tests/test_input_reservation.py",
                "backend/tests/test_spool_tail_recovery.py",
                "backend/tests/test_deepseek_asr.py",
                "backend/tests/test_summary_stage_recovery.py",
                "backend/tests/test_auth_scan_network.py",
                "backend/tests/test_gateway_capacity.py",
                "backend/tests/test_gateway_pressure.py",
                "backend/tests/test_avatar_recovery.py",
                "backend/tests/test_bili_read_recovery.py",
                "backend/tests/test_platform_read_timeouts.py",
                "backend/tests/test_douyin_identity.py",
                "backend/tests/test_douyin_identity_visit.py",
                "backend/tests/test_auto_capture.py::test_bilibili_monitor_uses_independent_room_probe_only_for_slow_or_temporary_read",
                "backend/tests/test_auto_capture.py::test_read_error_log_and_monitor_projection",
                "backend/tests/test_bili_trial.py::test_bili_auto_serial_connections",
                "backend/tests/test_identity_recovery.py::test_collector_monitor_can_start_while_other_platform_checks_identity",
                "backend/tests/test_identity_recovery.py::test_concurrent_recovery_respects_backoff_and_does_not_block_other_platform",
                "backend/tests/test_notice_live.py::test_transient_identity_and_monitor_failures_recover_independently",
            ],
            ["bash", "apps/web/scripts/check_ui.sh"],
        ]
        if args.verify
        else []
    )
    if not steps:
        return verify([], sys.stdout, service=service)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="finintel-live-check-",
        suffix=".log",
        delete=False,
    ) as report:
        code = verify(steps, report)
        print("验收退出码", code, file=report)
        print("验收摘要", report.name, "退出码", code)
        return code


def verify(
    steps: list[list[str]], report: IO[str], *, service: str = "collector"
) -> int:
    failed = False
    for command in [*steps, None]:
        try:
            idle = inspect_recording(report if steps else None)
            if not steps and service in OTHER_SERVICES:
                print(f"仅允许独立更新 {service}，不得打断 collector。未执行部署。")
                return 0
            if not idle:
                print(
                    "存在受保护对象，禁止打断 collector，停止后续检查。",
                    file=sys.stderr,
                )
                return 2
        except (
            OSError,
            ValueError,
            StopIteration,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ):
            if steps:
                print("未取得有效录制快照", file=report, flush=True)
            print(
                "未取得有效录制快照，请核对本机 Docker 权限、部署目标和数据库。",
                file=sys.stderr,
            )
            return 3
        if command is not None:
            failed |= run_suite(command, report) != 0
    print("仅代表查询时状态，部署前必须重新检查。未执行部署。")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
