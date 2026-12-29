"""M1-07 临时 PG17 完整编译、证据校验和迟到修订。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, build_fake_ai_stack
from finintel.ai.errors import SemanticValidationError
from finintel.ai.prompts import PromptSeedImporter
from finintel.db.models import RecordingGap, RecordingRun, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.timeline.progress import LiveAnalysisProgress, closeout_wait
from finintel.timeline.summary_view import summary_view
from finintel.timeline.transcript_final import (
    analysis_envelope,
    freeze_report,
    page_payload,
    ready_coverage,
    replay_report,
    windows,
)

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_final() -> None:
    asyncio.run(_run())


async def _run() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database)
        stack = await build_fake_ai_stack(
            database,
            repo_root=ROOT,
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        await PromptSeedImporter(database, stack.resources).import_all(publish=True)
        frozen = await freeze_report(stack, session)
        coverage = frozen.coverage
        async with database.session() as db:
            run = await db.scalar(select(RecordingRun).where(RecordingRun.session_id == session))
            assert run
            run.ended_at = datetime.now(UTC)
            run.process_info = {
                **run.process_info,
                "audio_batches": 1,
                "audio_dispatch_complete": True,
                "manifest_sha256": "a" * 64,
                "audio_dispatch_sha256": "b" * 64,
            }
            await db.flush()
            progress = LiveAnalysisProgress(
                audio_bps=10000, transcript_bps=5000, correction_bps=None, timeline_bps=None
            )
            with pytest.raises(ValueError, match="尾片仍在登记"):
                await ready_coverage(db, session)
            await closeout_wait(db, session, coverage.content_id, progress)
            assert "音频仍在登记" in progress.summary_message
            run.process_info = {**run.process_info, "audio_dispatch_sha256": "a" * 64}
            await db.flush()
            assert (await ready_coverage(db, session)).sealed_at == run.ended_at
            await closeout_wait(db, session, coverage.content_id, progress)
            assert "已有可用逐字稿，等待调度创建整场总结任务" in progress.summary_message
            await db.rollback()
        async with database.session() as db:
            waiting = Task(
                kind="live_segment.asr",
                content_id=coverage.content_id,
                state="WAITING_BUDGET",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={},
                control_reason="creator_summary_reserve",
            )
            db.add(waiting)
            await db.flush()
            assert await ready_coverage(db, session) == coverage
            waiting.result_manifest = {"side_effect_state": "unknown"}
            await db.flush()
            with pytest.raises(ValueError, match="在途"):
                await ready_coverage(db, session)
            waiting.result_manifest = {}
            waiting.control_reason = "system_day_limit"
            await db.flush()
            with pytest.raises(ValueError, match="在途"):
                await ready_coverage(db, session)
            # 首次冻结与复核时 PT-026 只产生独立阅读断点，原始转写与校对仍会影响报告。
            for kind in ("live_segment.asr", "live_segment.correct", "transcript.reading_layout"):
                waiting.kind = kind
                await db.flush()
                for lock in (False, True):
                    if kind == "transcript.reading_layout":
                        assert await ready_coverage(db, session, lock=lock) == coverage
                        with pytest.raises(ValueError, match="在途"):
                            await ready_coverage(db, session, wait_layout=True, lock=lock)
                    else:
                        with pytest.raises(ValueError, match="在途"):
                            await ready_coverage(db, session, lock=lock)
            await db.rollback()
        (line,) = coverage.lines
        lines = tuple(
            line.model_copy(
                update={"anchor_id": uuid4(), "start_ms": i * 1000, "end_ms": (i + 1) * 1000}
            )
            for i in range(65)
        )
        assert (
            tuple(x for page in windows(coverage.model_copy(update={"lines": lines})) for x in page)
            == lines
        )
        # 13 个断开的区间，即使总行数未到 32，也要分页保证可逐组闭合。
        separated = (lines[0], lines[1], *lines[3:27:2])
        first, second = windows(coverage.model_copy(update={"lines": separated}))
        assert first + second == separated
        assert second == (separated[-1],)
        groups = page_payload(first)["continuous_groups"]
        assert groups == [
            [str(lines[0].anchor_id), str(lines[1].anchor_id)],
            *[[str(item.anchor_id)] for item in first[2:]],
        ]
        with pytest.raises(ValueError, match="可信"):
            windows(coverage.model_copy(update={"lines": ()}))
        envelope = analysis_envelope(frozen.rebuild, coverage, (line,), page_payload((line,)))
        meta = envelope.payload["coverage"]
        assert "gap_count" not in meta
        assert meta["gap_counts_by_reason"] == {
            reason: sum(gap.reason == reason for gap in coverage.gaps)
            for reason in {gap.reason for gap in coverage.gaps}
        }
        refs = [str(line.anchor_id)]
        entry = {"heading": "回顾", "summary": "样本原文", "anchor_refs": refs, "state": "closed"}
        final = {"entries": [entry], "coverage_notes": []}
        section = {
            "heading": "回顾",
            "text": "样本原文",
            "kind": "creator_statement",
            "anchor_refs": refs,
            "evidence_refs": [],
        }
        report = {
            "title": "整场总结",
            "brief": "样本原文",
            "brief_anchor_refs": refs,
            "brief_evidence_refs": [],
            "sections": [section],
            "limitations": [],
        }
        result = await replay_report(stack, frozen, finals=(final,), report=report)
        view = summary_view(result, session_id=session, content_id=coverage.content_id)
        assert view.citations == (line,)
        extra = lines[1].model_copy(update={"text": "5月8日涨幅15％"})
        extra_refs = [str(extra.anchor_id)]
        chapter = {
            **report,
            "brief": "5月8日涨幅15%",
            "brief_anchor_refs": extra_refs,
            "sections": [{**section, "text": "涨幅5%", "anchor_refs": extra_refs}],
        }
        combined = result.model_copy(
            update={
                "coverage": coverage.model_copy(update={"lines": (line, extra)}),
                "chapters": (chapter,),
                "report": {**report, "brief": "涨幅15%"},
            }
        )
        checked = summary_view(combined, session_id=session, content_id=coverage.content_id)
        assert checked.citations == (line, extra)
        assert checked.sections[0].text == chapter["brief"]
        assert checked.sections[0].anchor_ids == (extra.anchor_id,)
        assert "未匹配" in checked.brief.text
        assert "未匹配" in checked.sections[-1].text
        assert combined.report["brief"] == "涨幅15%"
        from finintel.timeline.summary_view import ASSEMBLY_NOTE

        assembly = combined.model_copy(
            update={
                "report": {**report, "limitations": [ASSEMBLY_NOTE]},
                "timeline": (
                    entry,
                    {**entry, "summary": "无依据的涨幅5%", "anchor_refs": extra_refs},
                ),
                "chapters": (
                    {
                        **chapter,
                        "sections": [
                            {
                                **section,
                                "text": "当天涨幅15%。另称涨幅5%。",
                                "anchor_refs": extra_refs,
                            }
                        ],
                    },
                ),
            }
        )
        local = summary_view(assembly, session_id=session, content_id=coverage.content_id)
        assert local.sections[0].text == "样本原文"
        assert local.sections[1].text == "当天涨幅15%。"
        assert local.sections[1].anchor_ids == (extra.anchor_id,)
        assert "核对" in checked.limitations[-1]
        assert view.sections[0].anchor_ids == (line.anchor_id,)
        with pytest.raises(ValueError, match="场次"):
            summary_view(result, session_id=uuid4(), content_id=coverage.content_id)
        with pytest.raises(ValueError, match="未登记"):
            summary_view(
                result.model_copy(
                    update={"report": {**report, "brief_anchor_refs": [str(uuid4())]}}
                ),
                session_id=session,
                content_id=coverage.content_id,
            )
        assert result.coverage.partial
        assert result.coverage.transcribed_bps == 3333
        assert "未核验" in result.limitations[0]
        assert set(result.prompt_versions) == {"PT-004", "PT-010"}
        assert result == await replay_report(stack, frozen, finals=(final,), report=report)
        with pytest.raises(ValueError, match="窗口"):
            await replay_report(stack, frozen, finals=(), report=report)
        with pytest.raises(ValueError, match="完整闭合"):
            await replay_report(stack, frozen, finals=({**final, "entries": []},), report=report)
        with pytest.raises(SemanticValidationError):
            await replay_report(
                stack,
                frozen,
                finals=(final,),
                report={**report, "brief_anchor_refs": [str(uuid4())]},
            )
        with pytest.raises(SemanticValidationError, match=r"transcript_only.*博主陈述"):
            await replay_report(
                stack,
                frozen,
                finals=(final,),
                report={**report, "sections": [{**section, "kind": "ai_analysis"}]},
            )
        async with database.session_factory.begin() as db:
            db.add(
                RecordingGap(
                    session_id=session,
                    start_ms=3000,
                    end_ms=4000,
                    precision="SEGMENT",
                    reason="迟到缺口",
                )
            )
        with pytest.raises(ValueError, match="已变化"):
            await replay_report(stack, frozen, finals=(final,), report=report)
        fresh = await freeze_report(stack, session)
        updated = await replay_report(stack, fresh, finals=(final,), report=report)
        assert updated.input_hash != result.input_hash
        assert result.coverage.duration_ms == 3000
        assert updated.coverage.duration_ms == 4000
        split = await seed_ended(
            database, ((0, 1000, "开头"), (1000, 2000, ""), (2000, 3000, "下播"))
        )
        gap_input = await freeze_report(stack, split)
        both = [str(x.anchor_id) for x in gap_input.coverage.lines]
        with pytest.raises(ValueError, match="跨越缺失"):
            await replay_report(
                stack,
                gap_input,
                finals=({**final, "entries": [{**entry, "anchor_refs": both}]},),
                report=report,
            )
        empty = await seed_ended(database, ((0, 1000, ""),))
        with pytest.raises(ValueError, match="可信"):
            await freeze_report(stack, empty)
    finally:
        await database.dispose()
