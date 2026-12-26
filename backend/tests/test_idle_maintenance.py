"""Worker 空闲检查不取代真实扫描、阶段通知或分页。"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from finintel import healthcheck
from finintel.live_maintenance import SummaryWake, account_scanner
from finintel.live_policy import Stage
from finintel.recording.recovery import recover_page
from finintel.runtime.worker import fetch_poll_interval


@pytest.mark.parametrize("stage", ["asr", "correction"])
def test_old_sessions_sleep_until_due_but_live_is_immediate(stage: Stage) -> None:
    async def run() -> None:
        runtime = MagicMock()
        db = runtime.database.session.return_value.__aenter__.return_value
        db.scalar = AsyncMock(side_effect=[False, False, True, False])
        session = uuid4()
        scan = AsyncMock(return_value=None)
        observer = MagicMock()
        poll = account_scanner(runtime, stage, scan, observer=observer, defer_history=True)
        loop = asyncio.get_running_loop()
        start = loop.time()
        with (
            patch.object(loop, "time", return_value=start) as clock,
            patch(
                "finintel.live_maintenance.eligible_page", return_value=([session], None)
            ) as eligible,
        ):
            for second in (0, 1, 2, 3, 4, 8):
                clock.return_value = start + second
                assert await poll(None) is None
            assert db.scalar.await_count == 4
            assert scan.await_count == eligible.await_count == observer.success.call_count == 3

    asyncio.run(run())


@pytest.mark.parametrize("error", [True, False])
def test_old_sessions_keep_draining_until_last_page_succeeds(error: bool) -> None:
    async def run() -> None:
        runtime = MagicMock()
        db = runtime.database.session.return_value.__aenter__.return_value
        db.scalar = AsyncMock(return_value=False)
        sid, marker, cursor = uuid4(), uuid4(), uuid4()
        process = AsyncMock(side_effect=[OSError() if error else cursor, None])
        poll = account_scanner(runtime, "asr", process, defer_history=True)
        with patch(
            "finintel.live_maintenance.eligible_page",
            side_effect=[([sid], marker), ([], None), ([sid], None)],
        ) as pages:
            assert await poll(None) == marker
            assert await poll(marker) is None
            assert await poll(None) is None
            assert await poll(None) is None
            assert pages.await_count == 3
            assert process.await_args_list[-1].args == (sid, None if error else cursor)
            db.scalar.assert_awaited_once()

    asyncio.run(run())


def test_handoff_in_idle_period_checks_current_grant_before_dispatch() -> None:
    async def run() -> None:
        runtime = MagicMock()
        wake = SummaryWake()
        sid, content = uuid4(), uuid4()
        process = AsyncMock(return_value=None)
        poll = account_scanner(runtime, "correction", process, wake, defer_history=True)
        with (
            patch("finintel.live_maintenance.eligible_page", return_value=([], None)) as pages,
            patch(
                "finintel.live_maintenance.authorized_session", side_effect=[sid, None]
            ) as allowed,
        ):
            await poll(None)
            for _ in range(2):
                wake.receive(str(content))
                await poll(None)
            assert pages.await_count == 1
            assert allowed.await_count == 2
            process.assert_awaited_once_with(sid, None)

    asyncio.run(run())


def test_audio_page_reuses_only_matching_confirmed_manifests(tmp_path: Path) -> None:
    async def run() -> None:
        runtime = MagicMock()
        db = runtime.database.session.return_value.__aenter__.return_value
        db.execute = AsyncMock(return_value=MagicMock())
        db.get = AsyncMock(return_value=None)
        a, b, c = uuid4(), uuid4(), uuid4()
        db.execute.return_value.all.return_value = [
            (a, "ok", True),
            (b, "new", True),
            (c, "old", False),
        ]
        with patch("finintel.recording.recovery.dispatch_audio") as send:
            await recover_page(
                runtime, MagicMock(), tmp_path, completed_manifests={a: "ok", b: "old", c: "old"}
            )
        assert [call.args[3] for call in send.await_args_list] == [b, c]
        assert db.get.await_count == 2
        assert db.execute.await_count == 1

    asyncio.run(run())


def test_only_batch_workers_use_slow_fallback() -> None:
    assert fetch_poll_interval(["batch_analysis"]) == 5
    for queues in (
        [],
        ["realtime_analysis"],
        ["batch_analysis", "realtime_analysis"],
        ["unregistered"],
    ):
        assert fetch_poll_interval(queues) == 1


def test_probe_fast_path_preserves_role_checks() -> None:
    with patch.object(healthcheck, "_check_fake", return_value={}) as fake:
        for role in ("worker", "scheduler", "collector"):
            healthcheck._probe(["--role", role])
            fake.assert_called_with(role)
    with patch.object(healthcheck, "_check_authorization", return_value={}) as auth:
        healthcheck._probe(["--role", "collector", "--auth-channel"])
        auth.assert_called_once()
    with patch.object(healthcheck, "_check_api_http", return_value={}) as http:
        healthcheck._probe(["--role", "api", "--api-http"])
        http.assert_called_once()
    for args in (
        ["--role", "worker", "--api-http"],
        ["--role", "api", "--auth-channel"],
        ["--role", "worker", "--bad"],
    ):
        with pytest.raises(SystemExit):
            healthcheck._probe(args)


def test_heartbeat_process_avoids_network_and_deep_check_imports() -> None:
    root = Path(__file__).resolve().parents[1]
    code = """import sys
from finintel import healthcheck
healthcheck._check_fake=lambda role: {}
healthcheck._probe(['--role','worker'])
avoid={"argparse","asyncio","http.client","socket","tempfile","sqlalchemy"}
assert not avoid & sys.modules.keys()
"""
    subprocess.run(
        [sys.executable, "-S", "-c", code],
        env={**os.environ, "PYTHONPATH": str(root / "src")},
        check=True,
    )
