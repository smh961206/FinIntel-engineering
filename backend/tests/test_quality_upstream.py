"""ADR-331 五场重算只测本地身份、单步计划和版本切换，无数据库或模型外发。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Task
from finintel.quality_batch import BATCH_ID, SESSION_IDS
from finintel.quality_upstream import split_inputs, verify_text
from finintel.timeline import quality_windows as timeline
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.coverage import Coverage, Line
from finintel.transcription.reading_layout_jobs import Window
from finintel.transcription.real_correction import RealCorrection


def binding() -> dict[str, Any]:
    return {
        "batch_id": BATCH_ID,
        "prompt_ids": [str(uuid4()) for _ in range(3)],
        "base_version_id": str(uuid4()),
        "session_id": str(next(iter(SESSION_IDS))),
    }


def test_strict_manifest() -> None:
    b = binding()
    normal = {"semantic_inputs": {"raw": 1}}
    assert split_inputs(normal) == ({"raw": 1}, None)
    tagged = {"semantic_inputs": {"raw": 1, "quality_batch": b}, "quality_batch": b}
    assert split_inputs(tagged) == ({"raw": 1}, b)
    assert tagged["semantic_inputs"]["quality_batch"] == b
    for bad in (
        {"quality_batch": b, **normal},
        {**tagged, "quality_batch": None},
        {**tagged, "manual_live": {}},
        {**tagged, "quality_batch": binding()},
    ):
        with pytest.raises(ValueError, match="身份不一致"):
            split_inputs(bad)


def test_correction_guard_keeps_source_base_and_session() -> None:
    b = binding()
    spec = RealCorrection(
        session_id=UUID(b["session_id"]),
        content_id=uuid4(),
        segment_id=uuid4(),
        raw_version_id=uuid4(),
        anchor_id=uuid4(),
        seed_hash="abc",
        base_version_id=UUID(b["base_version_id"]),
    )
    db = AsyncMock(spec=AsyncSession)
    with patch("finintel.quality_batch.check_quality_batch", new_callable=AsyncMock) as check:
        asyncio.run(verify_text(db, b, spec))
        check.assert_awaited_once_with(db, b, "PT-025", spec.content_id)
        for k in ("base_version_id", "session_id"):
            with pytest.raises(ValueError, match=r"基线|场次"):
                asyncio.run(verify_text(db, {**b, k: str(uuid4())}, spec))
        check.assert_awaited_once()


def test_reading_guard_preserves_manual_and_absent_base() -> None:
    b = binding()
    spec = Window(
        content_id=uuid4(),
        window=0,
        part_no=1,
        digest="fixture",
        prompt_version_ids=tuple(UUID(s) for s in b["prompt_ids"]),
        pilot_hash="real",
    )
    db = AsyncMock(spec=AsyncSession)
    doc = NS(
        id=uuid4(),
        content_id=spec.content_id,
        current_version_id=UUID(b["base_version_id"]),
        state="active",
        kind="transcript",
    )
    with patch("finintel.quality_batch.check_quality_batch", new_callable=AsyncMock) as check:
        db.get.return_value = None
        asyncio.run(verify_text(db, {**b, "base_version_id": None}, spec))
        for base in (None, b["base_version_id"]):
            db.get.side_effect = [
                doc,
                NS(document_id=doc.id, origin="human", schema_version="transcript-reading.v1"),
            ]
            with pytest.raises(ValueError, match="不允许覆盖"):
                asyncio.run(verify_text(db, {**b, "base_version_id": base}, spec))
        with pytest.raises(ValueError, match="分段版本"):
            asyncio.run(verify_text(db, {**b, "prompt_ids": b["prompt_ids"][::-1]}, spec))
        check.assert_awaited_once()


def sample() -> Coverage:
    lines = tuple(
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            start_ms=10_000 * i,
            end_ms=10_000 * (i + 1),
            precision="segment",
            raw_text="测试",
            text="测试",
        )
        for i in range(31)
    )
    now = datetime.now(UTC)
    return Coverage(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        duration_ms=310000,
        audio_ms=310000,
        transcribed_ms=310000,
        corrected_ms=310000,
        audio_bps=10000,
        transcribed_bps=10000,
        corrected_bps=10000,
        partial=False,
        gaps=(),
        lines=lines,
    )


@pytest.mark.parametrize(("gap", "count"), [(1, 1), (30_000, 1), (30_001, 2)])
def test_rebuild_uses_live_gap_boundary(gap: int, count: int) -> None:
    coverage = sample()
    first, second = coverage.lines[:2]
    shifted = second.model_copy(
        update={"start_ms": second.start_ms + gap, "end_ms": second.end_ms + gap}
    )
    groups = timeline.partition(coverage.model_copy(update={"lines": (first, shifted)}))
    assert len(groups) == count
    assert [ref for group in groups for ref in group] == [first.anchor_id, second.anchor_id]
    with pytest.raises(ValueError, match="重复"):
        timeline.partition(coverage.model_copy(update={"lines": (first, first)}))


def test_topic_rejects_repeated_and_out_of_order_evidence() -> None:
    first, tail = timeline.partition(sample())
    assert len(first) == 30
    assert len(tail) == 1
    for refs in (first[::-1], first[:-1], (first[0],) * 30):
        with pytest.raises(ValueError, match="引用不完整"):
            timeline.closed_entry(
                {
                    "base_version_ref": "b",
                    "operations": [
                        {"op": "APPEND", "entry": {"anchor_refs": list(map(str, refs))}}
                    ],
                },
                first,
                "b",
            )


def test_topic_rebuild_checkpoint_and_atomic_promotion() -> None:
    async def run() -> None:
        b = binding()
        sid = UUID(b["session_id"])
        content = uuid4()
        db = AsyncMock(spec=AsyncSession)
        db.scalar.return_value = 9
        previous: list[Task] = []
        db.scalars.return_value = previous
        handler = cast(
            AnalysisHandler,
            NS(
                allowed=AsyncMock(return_value=content),
                pilot=NS(session_id="account"),
                stack=NS(
                    prompts=NS(
                        published_snapshot=AsyncMock(
                            return_value=NS(versions=[NS(id=UUID(k)) for k in b["prompt_ids"]])
                        )
                    )
                ),
            ),
        )
        coverage = sample()
        head = NS(id=UUID(b["base_version_id"]), origin="ai", schema_version="timeline-live-v1")
        version = uuid4()
        with (
            patch.object(timeline, "check_quality_batch", new_callable=AsyncMock),
            patch.object(timeline, "current_timeline", return_value=head),
            patch.object(timeline, "ready_coverage", return_value=coverage),
            patch.object(timeline, "read_inputs", return_value=NS(corrected={}, entity_hash=None)),
            patch.object(timeline, "publish", return_value=version) as publish,
        ):
            for index in range(2):
                step = await timeline.plan_window(db, handler, sid)
                assert step
                assert step.batch
                assert step.draft.semantic_inputs["page"] == index
                task = Task(
                    id=uuid4(),
                    state="RUNNING",
                    input_manifest=step.draft.manifest(),
                    idempotency_key=step.draft.idempotency_key(),
                )
                delta = {
                    "base_version_ref": str(head.id),
                    "operations": [
                        {
                            "op": "APPEND",
                            "entry": {
                                "anchor_refs": list(map(str, step.batch.anchor_ids)),
                                "heading": "话题",
                                "summary": "要点",
                                "state": "closed",
                            },
                        }
                    ],
                }
                result = await timeline.save_window(
                    db, handler, task, step.batch.model_copy(update={"delta": delta}), uuid4()
                )
                task.result_manifest = result
                task.state = "SUCCESS"
                previous.append(task)
                if index == 0:
                    publish.assert_not_awaited()
                    assert "result_version_ids" not in result
                    head.origin = "human"
                    with pytest.raises(ValueError, match="机器时间轴"):
                        await timeline.plan_window(db, handler, sid)
                    head.origin = "ai"
                    task.state = "FAILED"
                    with pytest.raises(ValueError, match="未完成"):
                        await timeline.plan_window(db, handler, sid)
                    task.state = "SUCCESS"
                else:
                    publish.assert_awaited_once()
                    assert publish.await_args is not None
                    assert publish.await_args.kwargs["final_rebuild"]
                    assert len(publish.await_args.args[1].anchor_ids) == 31
                    assert result["result_version_ids"] == [str(version)]
            head.id = version
            assert await timeline.plan_window(db, handler, sid) is None
            head.id = uuid4()
            with pytest.raises(ValueError, match="新修改"):
                await timeline.plan_window(db, handler, sid)

    asyncio.run(run())
