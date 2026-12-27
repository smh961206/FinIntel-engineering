"""在内存合成数据上验证只读筛选与停止条件，未连接实际部署。"""

import json
import sqlite3
import subprocess
import sys
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import ANY, patch

import check_live_recovery as gate
import pytest


@pytest.fixture(autouse=True)
def isolate_reports(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def test_protected_objects() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("clock_timestamp", 0, lambda: 100)
    try:
        db.executescript("""
            ATTACH ':memory:' AS finintel;
            CREATE TABLE finintel.creators(id, name);
            CREATE TABLE finintel.platform_accounts(
              id, creator_id, platform, room_binding_revision, room_binding_state, room_id, web_rid
            );
            CREATE TABLE finintel.live_sessions(id,account_id,room_id,state);
            CREATE TABLE finintel.monitor_cursors(account_id,kind,state,cursor_data);
            CREATE TABLE finintel.recording_runs(session_id,ended_at);
            CREATE TABLE finintel.recording_leases(session_id,account_id,expires_at);
            INSERT INTO finintel.creators VALUES (1,'申明辉');
            INSERT INTO finintel.platform_accounts VALUES
              (1,1,'douyin',3,'VERIFIED',NULL,'15600057606'),
              (2,1,'bilibili',1,'VERIFIED','8877477',NULL);
            INSERT INTO finintel.live_sessions VALUES
              (1,1,'15600057606','ACTIVE'), (2,2,'8877477','SUSPECT_END'),
              (3,1,'999','FINALIZING'), (4,2,'8877477','CLOSED');
            INSERT INTO finintel.monitor_cursors VALUES
              (1,'live','UNKNOWN','{"revision": 3}'), (2,'live','LIVE','{}'),
              (1,'live','OFFLINE','{"last_known":"LIVE","revision":2}'),
              (2,'live','OFFLINE','{}'), (2,'publication','UNKNOWN','{}');
            INSERT INTO finintel.recording_runs VALUES (4,NULL), (1,25);
            INSERT INTO finintel.recording_leases VALUES (4,2,100), (4,2,101);
        """)
        rows = [dict(row) for row in db.execute(gate.OBJECTS)]
        assert sorted(row["kind"] for row in rows if row["platform"] == "douyin") == [
            "直播会话",
            "直播会话",
            "直播监控",
            "直播监控",
        ]
        assert sorted(
            row["kind"] for row in rows if row["platform"] == "bilibili"
        ) == sorted(["直播会话", "直播监控", "录制运行", "录制租约"])
        assert all(set(row) == {"name", "platform", "kind"} for row in rows)
        # 即使账号关联丢失，仍需返回保护对象并让门禁停止。
        db.execute("DELETE FROM finintel.platform_accounts")
        unresolved = [dict(row) for row in db.execute(gate.OBJECTS)]
        assert len(unresolved) == len(rows)
        with (
            patch.object(gate, "target", return_value="fixture"),
            patch.object(
                gate,
                "docker",
                return_value=json.dumps({"time": "now", "objects": unresolved}),
            ),
            patch.object(gate, "run_suite") as run,
        ):
            assert gate.verify([["fixture"]], StringIO()) == 3
            run.assert_not_called()
    finally:
        db.close()


@pytest.mark.parametrize("kind", ["直播会话", "直播监控", "录制运行", "录制租约"])
@pytest.mark.parametrize(
    ("platform", "field", "room"),
    [("douyin", "web_rid", "15600057606"), ("bilibili", "room_id", "8877477")],
)
def test_former_exception_alone_blocks_collector_and_verification(
    platform: str, field: str, room: str, kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # 即使旧快照的实名、账号、房间和绑定版本全部命中，也必须单独阻断。
    row = {
        "name": "申明辉",
        "platform": platform,
        "kind": kind,
        field: room,
        "room_binding_state": "VERIFIED",
        "room": room,
        "room_binding_revision": 3,
        "revision": "3",
    }
    with (
        patch.object(gate, "target", return_value="fixture"),
        patch.object(
            gate, "docker", return_value=json.dumps({"time": "now", "objects": [row]})
        ),
        patch.object(gate, "run_suite", return_value=0) as run,
    ):
        assert gate.verify([], StringIO()) == 2
        assert gate.verify([["fixture"]], StringIO()) == 2
        run.assert_not_called()
    out = capsys.readouterr().out
    assert f'保护 "申明辉" {platform} {kind}' in out
    assert room not in out


@pytest.mark.parametrize(
    "service",
    [
        "web",
        "api",
        "worker",
        "batch-worker-1",
        "batch-worker-2",
        "scheduler",
        "db",
        "auth-egress",
    ],
)
def test_independent_deploy_does_not_wait_for_live(
    service: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", "--service", service]),
        patch.object(gate, "inspect_recording", return_value=False) as inspect,
        patch.object(gate, "run_suite") as run,
    ):
        assert gate.main() == 0
        inspect.assert_called_once()
        run.assert_not_called()
    assert f"仅允许独立更新 {service}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "target",
    [
        ["--service", "collector"],
        ["--service", "api", "--affects-collector"],
        ["--service", "auth-egress", "--affects-collector"],
    ],
)
@pytest.mark.parametrize(("idle", "expected"), [(False, 2), (True, 0)])
def test_direct_and_indirect_collector_changes_require_idle(
    target: list[str], idle: bool, expected: int
) -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", *target]),
        patch.object(gate, "inspect_recording", return_value=idle),
    ):
        assert gate.main() == expected


@pytest.mark.parametrize(
    "target",
    [
        ["--service", "collectro"],
        ["--service", "collector", "--service", "web"],
        ["--verify", "--service", "web"],
    ],
)
def test_reject_ambiguous_deployment_scope(target: list[str]) -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", *target]),
        patch.object(gate, "inspect_recording") as inspect,
        pytest.raises(SystemExit) as error,
    ):
        gate.main()
    assert error.value.code == 2
    inspect.assert_not_called()


def test_unknown_snapshot_never_means_idle() -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", "--service", "web"]),
        patch.object(gate, "inspect_recording", side_effect=ValueError()),
    ):
        assert gate.main() == 3


@pytest.mark.parametrize(
    "error", [ValueError(), subprocess.TimeoutExpired("docker", 10), False]
)
def test_stop_before_starting_anything(error: Exception | bool) -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", "--verify"]),
        patch.object(gate, "inspect_recording", side_effect=[error]),
        patch.object(gate, "run_suite") as run,
    ):
        assert gate.main() == (2 if error is False else 3)
        run.assert_not_called()


def test_recheck_before_browser() -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", "--verify"]),
        patch.object(gate, "inspect_recording", side_effect=[True, False]),
        patch.object(gate, "run_suite", return_value=0) as run,
    ):
        assert gate.main() == 2
        run.assert_called_once_with(
            ["bash", "scripts/test_m1_pipeline.sh", "--live-recovery"],
            ANY,
        )


def test_default_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    with (
        patch("sys.argv", ["check_live_recovery.py"]),
        patch.object(
            gate,
            "docker",
            side_effect=[
                "unix:///fixture",
                "0123456789ab db\n0123456789ac collector",
                json.dumps({"time": "fixture", "objects": []}),
            ],
        ) as docker,
        patch("subprocess.run") as run,
    ):
        assert gate.main() == 0
        run.assert_not_called()
        assert [call.args[0] for call in docker.call_args_list] == [
            "context",
            "ps",
            "exec",
        ]
        assert "BEGIN READ ONLY;" in docker.call_args.kwargs["query"]
        assert "SET LOCAL ROLE finintel_app;" in docker.call_args.kwargs["query"]


def test_saved_summary_includes_gate_counts_without_creator_or_room(
    tmp_path: Path,
) -> None:
    rows = [
        {
            "kind": "直播会话",
            "name": name,
            "platform": "bilibili",
            "room_binding_state": "VERIFIED",
            "room_id": "8877477",
            "room": "8877477",
        }
        for name in ("申明辉", "其他博主")
    ]
    with (
        patch("sys.argv", ["check_live_recovery.py", "--verify"]),
        patch.object(gate, "target", return_value="fixture"),
        patch.object(
            gate, "docker", return_value=json.dumps({"time": "now", "objects": rows})
        ),
        patch.object(gate, "run_suite") as run,
    ):
        assert gate.main() == 2
        run.assert_not_called()
    (report,) = tmp_path.glob("finintel-live-check-*.log")
    assert report.read_text().splitlines() == [
        "录制保护检查 now 受保护 2",
        "验收退出码 2",
    ]


def test_check_after_each_suite_and_retain_failure() -> None:
    with (
        patch("sys.argv", ["check_live_recovery.py", "--verify"]),
        patch.object(gate, "inspect_recording", return_value=True) as checks,
        patch.object(gate, "run_suite", side_effect=[1, 0, 0]) as run,
    ):
        assert gate.main() == 1
        assert checks.call_count == 4
        assert run.call_count == 3
        assert run.call_args.args[0] == ["bash", "apps/web/scripts/check_ui.sh"]


def test_summary_only_records_test_locations_and_status() -> None:
    report = StringIO()
    sample = (
        "tests/integration/test_work.py:87: in execute\n"
        "E   sqlalchemy.exc.IntegrityError: private\n"
        "FAILED tests/integration/test_work.py::test_checkout[private] - private\n"
        "1 failed, 21 passed, 1 warning in 7.25s\n"
        "本次界面验收目录 /var/folders/test/T//finintel-ui.X2Y9Zo\n"
        "本次界面验收目录 private /tmp/finintel-ui.X2Y9Zo\n"
        "失败 read_feedback，详见 /tmp/private\n"
        "通过 overview\n"
        "private"
    )
    code = gate.run_suite([sys.executable, "-c", f"print({sample!r}); exit(1)"], report)
    assert code == 1
    summary = report.getvalue()
    assert "private" not in summary
    assert "tests/integration/test_work.py:87" in summary
    assert "sqlalchemy.exc.IntegrityError" in summary
    assert "test_checkout" in summary
    assert "1 failed, 21 passed" in summary
    assert "本次界面验收目录 /var/folders/test/T//finintel-ui.X2Y9Zo" in summary
    assert "失败 read_feedback" in summary
    assert "通过 overview" in summary
    assert "退出码 1" in summary
