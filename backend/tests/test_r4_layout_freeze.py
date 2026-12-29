"""D09-12 回归。用合成行执行阅读投影、冻结和 PT-010 调度，不连接数据库。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TranscriptSegment,
    VersionEntity,
)
from finintel.runtime.errors import TaskSuperseded
from finintel.timeline import analysis, coverage, final_store, transcript_final
from finintel.timeline.analysis import AnalysisHandler, Plan
from finintel.timeline.progress import LiveAnalysisProgress, closeout_wait
from finintel.timeline.summary_tasks import WORKFLOW, SummaryStage
from finintel.transcription import reading_layout as layout
from finintel.transcription.reading_query import current_layouts
from test_ai_prompts import snapshot
from test_analysis_round_policy import pilot
from test_live_reading_schedule import fragment
from test_summary_stage_recovery import _chapter, _task

LAYOUT = "transcript.reading_layout"


class SessionFixture:
    """同场单片、已校对、尾部有已知缺口。只模拟查询返回行和外层准入。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.session, self.content = uuid4(), uuid4()
        self.source = fragment(0, "首句。第二句。").model_copy(
            update={"corrected_version_id": uuid4()}
        )
        self.raw = "守句。第二句。"
        self.raw_doc, self.corrected_doc = uuid4(), uuid4()
        self.artifact, self.media = uuid4(), uuid4()
        self.gap = coverage.Missing(
            start_ms=30000, end_ms=31000, precision="SEGMENT", reason="DISCONNECTED"
        )
        self.running: str | None = None
        self.records: list[Task] = []
        self.current = AsyncMock(return_value=(None, None))
        self.db = Mock(spec=AsyncSession)
        self.db.get.return_value = SimpleNamespace(
            content_id=self.content,
            state="CLOSED",
            platform_state="OFFLINE",
            ended_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        self.db.scalar.side_effect = self.scalar
        self.db.scalars.side_effect = self.scalars
        self.db.execute.side_effect = self.execute
        self.stack = MagicMock()
        self.stack.runtime.database.session.return_value.__aenter__.return_value = self.db
        self.handler = AnalysisHandler(
            self.stack, pilot(self.session).model_copy(update={"session_id": "account"})
        )
        summary = snapshot("PT-010")
        rebuild = replace(
            snapshot("PT-004"),
            global_layer=summary.global_layer,
            finance_layer=summary.finance_layer,
        )
        self.stack.prompts.published_snapshot = AsyncMock(
            side_effect={"PT-004": rebuild, "PT-010": summary}.__getitem__
        )
        monkeypatch.setattr(self.handler, "allowed", AsyncMock(return_value=self.content))
        monkeypatch.setattr(
            self.handler, "report_snapshots", AsyncMock(return_value=(rebuild, summary))
        )
        monkeypatch.setattr(analysis, "current", self.current)
        monkeypatch.setattr("finintel.timeline.summary_tasks.current", self.current)
        monkeypatch.setattr(analysis, "needs_final_timeline", AsyncMock(return_value=False))
        monkeypatch.setattr(final_store, "current", self.current)
        monkeypatch.setattr(transcript_final, "processing_blocked", AsyncMock(return_value=False))
        monkeypatch.setattr(
            coverage, "audio_gaps", AsyncMock(side_effect=lambda *a, **kw: [self.gap])
        )

    def scalar(self, query: Select[Any]) -> object:
        entity = query.column_descriptions[0]["entity"]
        if entity is LiveSession:
            return "CLOSED"
        if entity is RecordingRun:
            return None
        # 只模拟一条普通 RUNNING 任务。等待哪些种类由实际收尾查询决定。
        assert entity is Task
        dialect: type[Dialect] = postgresql.dialect
        params = query.compile(dialect=dialect()).params
        assert params
        assert self.content in params.values()
        return uuid4() if self.running in params["kind_1"] else None

    def scalars(self, query: Select[Any]) -> object:
        entity = query.column_descriptions[0]["entity"]
        if entity is RecordingRun:
            return [
                SimpleNamespace(
                    ended_at=self.db.get.return_value.ended_at,
                    state="STOPPED",
                    process_info={"last_end_ms": 31000},
                )
            ]
        if entity is TranscriptSegment:
            row = SimpleNamespace(
                **self.source.model_dump(), artifact_id=self.artifact, raw_document_id=self.raw_doc
            )
            return Mock(all=Mock(return_value=[row]))
        assert entity is Task
        params = query.compile().params
        assert params
        return [
            t
            for t in self.records
            if t.input_manifest["semantic_inputs"]["digest"] in params.values()
        ]

    def execute(self, query: Select[Any]) -> object:
        entity = query.column_descriptions[0]["entity"]
        line = self.source
        if entity is MediaSegment:
            media = SimpleNamespace(
                id=self.media,
                artifact_id=self.artifact,
                start_ms=line.start_ms,
                end_ms=line.end_ms,
                track="audio",
            )
            return [(media, SimpleNamespace(content_id=self.content, part_no=1, kind="audio"))]
        if entity is Document:
            params = query.compile().params
            assert params
            assert "raw_asr" in params.values()
            if "transcript" in params.values():
                assert [self.corrected_doc] in params.values()
                return [
                    (
                        self.corrected_doc,
                        line.corrected_version_id,
                        line.text,
                        line.raw_version_id,
                        line.anchor_id,
                    )
                ]
            raw = SimpleNamespace(id=line.raw_version_id, body=self.raw, agent_run_id=None)
            anchor = SimpleNamespace(
                id=line.anchor_id,
                media_segment_id=self.media,
                artifact_id=self.artifact,
                quote_text=self.raw,
                part_no=1,
                start_ms=line.start_ms,
                end_ms=line.end_ms,
                precision=line.precision,
            )
            return [(self.raw_doc, raw, anchor)]
        if entity is SourceAnchor:
            return [(line.anchor_id, line.raw_version_id, self.corrected_doc)]
        if entity is VersionEntity:
            return []
        if entity is DocumentVersion:
            if len(query.column_descriptions) == 1:  # 发布前锁定输入版本
                return []
            return [(self.layout_version, False)]
        assert entity is TranscriptSegment
        return Mock(mappings=Mock(return_value=[line.model_dump()]))

    def reflow(self, *, split: bool) -> layout.ReadingBreaks:
        lines = (self.source,)
        options = layout.candidates(lines, 0)
        selected = layout.system_selection(options)
        if split:
            selected = selected.model_copy(
                update={"paragraph_end_refs": selected.sentence_end_refs}
            )
        self.layout_version = DocumentVersion(
            id=uuid4(),
            document_id=layout.document_id(self.content, 1, 0),
            schema_version=layout.SCHEMA_VERSION,
            input_hash=layout.input_digest(lines),
            payload={"annotations": layout.compile_selection(options, selected), "simulated": True},
        )
        result = asyncio.run(current_layouts(self.db, self.content, boundaries=frozenset()))
        return result[self.source.id][1]

    def plan(self) -> Plan | None:
        return asyncio.run(self.handler.plan(live=False, selected=self.session))


async def _verify_authority(stage: SummaryStage) -> None:
    await stage.authority()


@pytest.fixture
def case(monkeypatch: pytest.MonkeyPatch) -> SessionFixture:
    return SessionFixture(monkeypatch)


def test_first_summary_runs_during_layout_and_same_request_resumes(
    case: SessionFixture,
) -> None:
    case.running = LAYOUT
    frozen = asyncio.run(transcript_final.freeze_report(case.stack, case.session))
    first = case.plan()
    assert first
    assert first.frozen == frozen
    case.running = None
    completed = case.plan()
    assert completed
    assert completed.draft.idempotency_key() == first.draft.idempotency_key()
    assert first.draft.semantic_inputs["request_key"] == "chapter_page:0"
    case.records.append(_task(first, "RUNNING"))
    case.running = LAYOUT
    resumed = case.plan()
    assert resumed
    assert resumed.draft.idempotency_key() == first.draft.idempotency_key()


def test_reflow_preserves_digest_and_does_not_resubmit_published_summary(
    case: SessionFixture,
) -> None:
    before = case.reflow(split=False)
    first = case.plan()
    assert first
    assert first.frozen
    after = case.reflow(split=True)
    assert before.layout_version_id != after.layout_version_id
    assert before.sentence_ends == after.sentence_ends
    assert before.paragraph_ends != after.paragraph_ends
    second = case.plan()
    assert second
    assert second.frozen == first.frozen
    assert first.draft.idempotency_key() == second.draft.idempotency_key()
    head = DocumentVersion(
        id=uuid4(), input_hash=first.frozen.digest, agent_run_id=uuid4(), payload={}
    )
    case.current.return_value = (None, head)
    runtime = case.stack.runtime
    runtime.release_waiting_tasks = AsyncMock()
    runtime.create_task = AsyncMock()
    for running in (LAYOUT, None):
        case.running = running
        assert asyncio.run(case.handler.scan(runtime, live=False, selected=case.session)) is None
    runtime.create_task.assert_not_awaited()


def test_layout_does_not_restart_successful_chapters_or_bypass_publish_base(
    case: SessionFixture,
) -> None:
    first = case.plan()
    assert first
    assert first.frozen
    chapter = _chapter([str(case.source.anchor_id)])
    task = _task(first, "SUCCESS")
    run = str(uuid4())
    task.result_manifest = {
        "chapters": [chapter],
        "run_ids": [run],
        "workflows": {
            WORKFLOW: {
                "steps": {
                    "chapter_page:0": {
                        "output": chapter,
                        "run_id": run,
                        "digest": first.frozen.digest,
                    }
                }
            }
        },
    }
    case.records.append(task)
    case.running = LAYOUT
    case.reflow(split=True)
    next_plan = case.plan()
    assert next_plan
    assert next_plan.draft.semantic_inputs["request_key"] == "overview:0"
    assert next_plan.leaf_chapters == (chapter,)
    assert next_plan.source_runs == (run,)
    ctx = MagicMock(manifest=_task(next_plan, "RUNNING").input_manifest)
    asyncio.run(_verify_authority(SummaryStage(case.handler, ctx, next_plan)))
    report = asyncio.run(transcript_final.assemble_report(case.stack, first.frozen, (), chapter))
    case.current.return_value = (None, DocumentVersion(id=uuid4()))
    with pytest.raises(ValueError, match="报告基线已变化"):
        asyncio.run(final_store.publish_report(case.db, report, None, uuid4(), None))
    case.current.assert_awaited_with(case.db, case.session, case.content, lock=True)
    case.db.add.assert_not_called()


@pytest.mark.parametrize("kind", ["live_segment.asr", "live_segment.correct"])
def test_unfinished_text_still_blocks_before_and_after_freeze(
    case: SessionFixture, kind: str
) -> None:
    first = case.plan()
    assert first
    case.running = kind
    with pytest.raises(ValueError, match="仍有在途文字任务"):
        case.plan()
    task = _task(first, "RUNNING")
    case.records.append(task)
    with pytest.raises(ValueError, match="仍有在途文字任务"):
        case.plan()
    stage = SummaryStage(case.handler, MagicMock(manifest=task.input_manifest), first)
    with pytest.raises(ValueError, match="仍有在途文字任务"):
        asyncio.run(_verify_authority(stage))


@pytest.mark.parametrize(
    "change",
    ["raw_version_id", "anchor_id", "corrected_version_id", "text", "start_ms", "gap_reason"],
)
def test_changed_evidence_invalidates_frozen_summary_before_request_and_publish(
    case: SessionFixture, change: str
) -> None:
    first = case.plan()
    assert first
    assert first.frozen
    task = _task(first, "RUNNING")
    case.records.append(task)
    ctx = MagicMock(manifest=task.input_manifest)
    report = asyncio.run(
        transcript_final.assemble_report(case.stack, first.frozen, (), {"limitations": []})
    )
    if change == "gap_reason":
        case.gap = case.gap.model_copy(update={"reason": "AUDIO_MISSING"})
    else:
        # 单字段敏感性对照。实际改稿会同时产生新版本。
        value = {"text": "首句。更正第二句。", "start_ms": 100}.get(change, uuid4())
        case.source = case.source.model_copy(update={change: value})
    with pytest.raises(TaskSuperseded, match="冻结输入已变化"):
        asyncio.run(_verify_authority(SummaryStage(case.handler, ctx, first)))
    with pytest.raises(ValueError, match="覆盖已变化"):
        asyncio.run(final_store.publish_report(case.db, report, None, uuid4(), None))
    case.db.add.assert_not_called()
    updated = case.plan()
    assert updated
    assert updated.frozen
    assert first.frozen.digest != updated.frozen.digest
    assert first.draft.idempotency_key() != updated.draft.idempotency_key()


@pytest.mark.parametrize(
    ("running", "reason"),
    [
        (LAYOUT, "DISPATCH"),
        ("live_segment.correct", "TEXT"),
        ("live_segment.asr", "TEXT"),
        (None, "DISPATCH"),
    ],
)
def test_summary_progress_waits_only_for_text_changes(
    case: SessionFixture, running: str | None, reason: str
) -> None:
    view = LiveAnalysisProgress(
        audio_bps=9677,
        transcript_bps=9677,
        correction_bps=9677,
        timeline_bps=None,
        summary_state="WAITING",
    )
    clock = Mock(scalar_one=Mock(return_value=case.db.get.return_value.ended_at))
    no_expired_lease = Mock(first=Mock(return_value=None))
    case.db.execute.side_effect = [clock, no_expired_lease]
    case.running = running
    asyncio.run(closeout_wait(case.db, case.session, case.content, view))
    assert view.summary_wait_reason == reason
