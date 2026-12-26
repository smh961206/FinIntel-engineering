"""M1-09 扫描证据仅来自实际调度，不能替代调度。"""

import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import NoticeObservation, RecordingRun
from finintel.db.session import Database
from finintel.live_maintenance import account_scanner
from finintel.notice_pipeline import _scanner_signals, _tasks, running_grace
from finintel.pipeline_observation import (
    REGISTRY,
    SCOPE,
    PipelineObserver,
    ScanPage,
    audio_dispatch_failed,
    observe_audio_read,
    observe_submission,
)
from finintel.recording.recovery import recover_page
from finintel.runtime.service import ClaimedAttempt, HeartbeatResult, TaskDraft, TaskRuntime
from finintel.runtime.states import TaskControl
from finintel.runtime.worker import LeaseGuard


def _summary(content: UUID, digest: str) -> TaskDraft:
    return TaskDraft(
        kind="live.summary",
        content_id=content,
        queue="batch_analysis",
        workflow_key="live",
        workflow_version="1",
        scope_key="fixture",
        node_id="PT-010",
        config_signature="fixture",
        semantic_inputs={
            "digest": digest,
            "request_key": "chapter_page:0",
            "secret": "不应记录样本正文",
        },
    )


def test_observation_only_records_uncommitted_candidates_and_resets_on_input_change() -> None:
    sid, content = uuid4(), uuid4()
    now = datetime.now(UTC)
    observer = PipelineObserver({"summary": 30}, now)
    draft = _summary(content, "1" * 64)
    page = ScanPage("summary", sid)
    with page.tracking(), observe_submission(draft):
        pass
    assert not page.missing
    for seconds, identity in ((0, "1"), (89, "1"), (90, "2")):
        missed = ScanPage("summary", sid)
        candidate = _summary(content, identity * 64)
        with (
            pytest.raises(OSError, match="建单错误"),
            missed.tracking(),
            observe_submission(candidate),
        ):
            raise OSError("建单错误")
        observer.observe(missed, now + timedelta(seconds=seconds), complete=False, retry=True)
        values = next(iter(observer.rounds.values())).missing
        assert list(values) == [candidate.idempotency_key()]
        assert "不应记录" not in str(values)
    assert values[candidate.idempotency_key()]["first"] == (now + timedelta(seconds=90)).isoformat()
    observer.observe(ScanPage("summary", sid), now + timedelta(seconds=120), complete=True)
    assert not observer.rounds


def test_partial_page_keeps_other_candidates_until_the_whole_cursor_finishes() -> None:
    observer = PipelineObserver({"reading": 10}, datetime.now(UTC))
    sid = uuid4()
    page = ScanPage("reading", sid, {"key": {"content": str(uuid4())}})
    observer.observe(page, datetime.now(UTC), complete=False)
    observer.observe(ScanPage("reading", sid), datetime.now(UTC), complete=True)
    assert observer.rounds
    observer.observe(ScanPage("reading", sid), datetime.now(UTC), complete=False)
    assert observer.rounds
    observer.observe(ScanPage("reading", sid), datetime.now(UTC), complete=True)
    assert not observer.rounds


def test_scanner_records_success_after_page_not_on_worker_heartbeat_or_failure() -> None:
    async def run() -> None:
        runtime = MagicMock(spec=TaskRuntime)
        runtime.database = MagicMock()
        observer = PipelineObserver({"summary": 30}, datetime.now(UTC))
        scan = AsyncMock(side_effect=[OSError("不可记录的输入"), None])
        poll = account_scanner(runtime, "summary", scan, observer=observer)
        with patch("finintel.live_maintenance.eligible_page", return_value=([uuid4()], None)):
            await poll(None)
            assert not observer.scans
            await poll(None)
            assert list(observer.scans) == ["summary"]

    asyncio.run(run())


def test_scan_outage_is_not_a_missing_task_or_disabled_scanner() -> None:
    async def run() -> None:
        db = MagicMock(spec=AsyncSession)
        now = datetime.now(UTC)
        data = {
            "worker": "fixture",
            "periods": {"summary": 30, "asr": 1},
            "started": now.isoformat(),
            "scans": {},
        }
        db.get.return_value = NoticeObservation(key=REGISTRY, data=data, observed_at=now)
        db.execute.return_value = []
        assert not await _scanner_signals(db, now + timedelta(seconds=89))
        signals = await _scanner_signals(db, now + timedelta(seconds=90))
        assert [s.key for s in signals] == ["pipeline.scan.asr"]
        signals = await _scanner_signals(db, now + timedelta(seconds=91))
        assert {s.reason for s in signals} == {"PIPELINE_SCAN_STALLED"}
        assert len(signals) == 2
        data["scans"] = {"summary": (now + timedelta(seconds=91)).isoformat()}
        assert len(await _scanner_signals(db, now + timedelta(seconds=92))) == 1
        db.execute.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            await _scanner_signals(db, now)

    asyncio.run(run())


def test_failed_evidence_write_does_not_discard_business_observation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = datetime.now(UTC)
    worker = PipelineObserver({"summary": 30}, now)
    database = MagicMock(spec=Database)
    database.session_factory = MagicMock()
    database.session_factory.begin.side_effect = RuntimeError("凭据和原始日志不可输出")
    worker.success("summary", now)
    asyncio.run(worker.flush(database, now))
    assert worker.dirty
    assert not worker.registered
    assert "凭据和原始日志" not in caplog.text


def test_restart_carries_legacy_clocks_and_respects_rechecks_before_registration() -> None:
    async def run() -> None:
        start = datetime.now(UTC)
        last = start + timedelta(seconds=8)
        now = last + timedelta(seconds=95)
        db = MagicMock(spec=AsyncSession)
        db.get.return_value = NoticeObservation(
            key=REGISTRY,
            data={
                "worker": "legacy",
                "started": start.isoformat(),
                "periods": {"asr": 1, "summary": 30, "timeline": 15, "correction": 1},
                "scans": {"summary": last.isoformat(), "timeline": last.isoformat()},
            },
        )
        checked, waiting = uuid4(), uuid4()
        old = {
            "missing": {},
            "audio": {"audio.input": {"first": start.isoformat(), "last": last.isoformat()}},
        }
        db.execute.return_value = [(f"{SCOPE}asr.{sid}", old) for sid in (checked, waiting)]
        worker = PipelineObserver({"asr": 1, "summary": 30, "timeline": 20}, now)
        worker.observe(ScanPage("asr", checked), now, complete=True)
        worker.observe(ScanPage("asr", waiting, unverified={"audio.input"}), now, complete=True)
        await worker._resume(db)
        assert set(worker.rounds) == {f"{SCOPE}asr.{waiting}"}
        assert worker.enabled == {"asr": start.isoformat(), "summary": start.isoformat()}
        assert worker.scans == {"summary": last.isoformat()}
        db.get.return_value.data = {
            "worker": worker.worker,
            "started": now.isoformat(),
            "periods": worker.periods,
            "scans": worker.scans,
            "enabled": worker.enabled,
        }
        db.execute.return_value = []
        assert {s.key for s in await _scanner_signals(db, now)} == {
            "pipeline.scan.asr",
            "pipeline.scan.summary",
        }
        worker.success("summary", now)
        assert [s.key for s in await _scanner_signals(db, now)] == ["pipeline.scan.asr"]

    asyncio.run(run())


def test_missing_manifest_before_submission_is_redacted_and_does_not_stop_scanning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        runtime = MagicMock(spec=TaskRuntime)
        runtime.database = MagicMock()
        db = runtime.database.session.return_value.__aenter__.return_value
        sid, key = uuid4(), uuid4()
        db.execute = AsyncMock(return_value=MagicMock())
        db.execute.return_value.all.return_value = [(key, "敏感清单", False)]
        observer = PipelineObserver({"asr": 1}, datetime.now(UTC))

        async def scan(session: UUID, after: UUID | None) -> UUID | None:
            return await recover_page(
                runtime,
                MagicMock(spec=ProviderRegistry),
                tmp_path,
                after=after,
                real_sessions=(session,),
            )

        poll = account_scanner(runtime, "asr", scan, observer=observer)
        with (
            patch("finintel.live_maintenance.eligible_page", return_value=([sid], None)),
            patch(
                "finintel.recording.recovery.dispatch_audio",
                side_effect=[
                    ValueError("敏感供应商错误"),
                    FileNotFoundError("敏感路径"),
                    FileNotFoundError("敏感路径"),
                    FileNotFoundError("敏感路径"),
                    [],
                ],
            ),
        ):
            await poll(None)
            assert not observer.rounds
            for _ in range(3):
                await poll(None)
                failures = next(iter(observer.rounds.values())).missing
                assert next(iter(failures)).startswith(f"audio.{key}.")
                assert len(failures) == 1
                assert "敏感" not in str(failures)
            assert "asr" in observer.scans
            await poll(None)
            assert not observer.rounds
        runtime.create_task.assert_not_called()

    asyncio.run(run())
    assert "敏感" not in caplog.text


def test_manifest_read_and_dispatch_failures_are_not_conflated() -> None:
    sid = uuid4()
    current = RecordingRun(id=uuid4(), process_info={"manifest_sha256": "b" * 64})
    prior = RecordingRun(id=uuid4(), process_info={"manifest_sha256": "a" * 64})
    page = ScanPage("asr", sid)
    with page.tracking():
        with observe_audio_read(current):
            pass
        audio_dispatch_failed(current.id, "b" * 64, FileNotFoundError("解码器"))
        assert not page.missing
        with pytest.raises(ValueError, match="清单"), observe_audio_read(prior):
            raise ValueError("清单损坏")
        audio_dispatch_failed(current.id, "b" * 64, ValueError("前序未完成"))
        assert list(page.missing.values()) == [{"run": str(prior.id)}]


class _Running(NamedTuple):
    task: UUID
    state: str
    kind: str
    sid: UUID
    platform: str
    updated_at: datetime
    lost: bool
    generation: int
    attempt_id: UUID
    running_since: datetime
    deadline_at: datetime | None
    progress_at: datetime | None


def test_renewals_alone_do_not_hide_an_indefinitely_waiting_handler() -> None:
    async def run() -> None:
        runtime = MagicMock(spec=TaskRuntime)
        renewed = asyncio.Event()
        blocked = asyncio.Event()
        start = datetime.now(UTC)
        when = start + running_grace("asr")

        async def pulse(*args: object, **kwargs: object) -> HeartbeatResult:
            if runtime.heartbeat.await_count >= 2:
                renewed.set()
            return HeartbeatResult(True, TaskControl.NONE, "ok")

        runtime.heartbeat.side_effect = pulse
        handler = asyncio.create_task(blocked.wait())
        guard = LeaseGuard(
            runtime, MagicMock(spec=ClaimedAttempt), heartbeat_seconds=0.01, lease_seconds=30
        )
        try:
            async with guard:
                await asyncio.wait_for(renewed.wait(), timeout=2)
                assert not handler.done()
                assert not guard.revoked.is_set()
                row = _Running(
                    uuid4(),
                    "RUNNING",
                    "live_segment.asr",
                    uuid4(),
                    "douyin",
                    when,
                    False,
                    1,
                    uuid4(),
                    start,
                    None,
                    None,
                )
                db = MagicMock(spec=AsyncSession)
                result = MagicMock()
                result.all.return_value = [row]
                db.execute.side_effect = [
                    result,
                    [],
                    result,
                    [],
                    result,
                    [(row.attempt_id, start, None, 600.0)],
                ]
                assert not await _tasks(db, when - timedelta(seconds=1))
                alarms = await _tasks(db, when)
                assert [(s.object_id, s.reason) for s in alarms] == [
                    (row.task, "PIPELINE_TASK_STALLED")
                ]
                assert not await _tasks(db, when)
        finally:
            blocked.set()
            await handler

    asyncio.run(run())


def test_scheduler_inspection_does_not_require_worker_providers() -> None:
    """Scheduler 的最小镜像没有付费请求客户端，巡检只依赖准入判定。"""
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys; sys.modules['httpx'] = None; import finintel.notice_pipeline",
        ],
        cwd=Path(__file__).resolve().parents[1] / "src",
        check=True,
        timeout=20,
    )
