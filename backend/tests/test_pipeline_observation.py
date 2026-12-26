"""M1-09 扫描证据仅来自实际调度，不能替代调度。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import NoticeObservation
from finintel.db.session import Database
from finintel.live_maintenance import account_scanner
from finintel.notice_pipeline import _scanner_signals
from finintel.pipeline_observation import REGISTRY, PipelineObserver, ScanPage, observe_submission
from finintel.runtime.service import TaskDraft, TaskRuntime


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
    database.session.side_effect = RuntimeError("凭据和原始日志不可输出")
    worker.success("summary", now)
    asyncio.run(worker.flush(database, now))
    assert worker.dirty
    assert not worker.registered
    assert "凭据和原始日志" not in caplog.text
