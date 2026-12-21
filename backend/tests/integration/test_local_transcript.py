"""只在临时 PG17 显式传入本地样本。输出统计，不输出原文。"""

import asyncio
import itertools
import json
import os
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel, Field
from test_coverage_db import seed_ended

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.db.models import RecordingGap
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.runtime.config import load_runtime_config
from finintel.timeline.live_window import next_window
from finintel.timeline.summary_view import summary_view
from finintel.timeline.transcript_final import freeze_report, replay_report, windows
from finintel.timeline.trigger import scan_revisions

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("M004_APP_ASYNC_DSN") or not os.getenv("LOCAL_TRANSCRIPT_SAMPLE"),
        reason="需要临时 PG17 与本地授权样本",
    ),
]


class Chapter(BaseModel):
    heading: str
    text: str
    segments: list[int] = Field(min_length=1)


class Annotation(BaseModel):
    title: str
    brief: str
    brief_segments: list[int] = Field(min_length=1)
    sections: list[Chapter] = Field(min_length=1)


def test_local_replay() -> None:
    sample = json.loads(Path(os.environ["LOCAL_TRANSCRIPT_SAMPLE"]).read_text())
    segments = tuple((row["start"], row["end"], row["text"]) for row in sample["segments"])
    assert all(0 <= left < right for left, right, _ in segments)
    assert all(a[1] <= b[0] for a, b in itertools.pairwise(segments))
    annotation = Annotation.model_validate(sample["annotation"]) if "annotation" in sample else None
    output = asyncio.run(_run(segments, sample["gaps"], annotation))
    asyncio.run(_run(segments, sample["gaps"], annotation, automatic=True))
    if path := os.getenv("LOCAL_TRANSCRIPT_OUTPUT"):
        with open(
            path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)
        ) as file:
            file.write(output)


async def _run(
    segments: tuple[tuple[int, int, str], ...],
    gaps: list[dict[str, object]],
    annotation: Annotation | None,
    *,
    automatic: bool = False,
) -> str:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database, segments)
        async with database.session_factory.begin() as db:
            db.add_all(RecordingGap(session_id=session, **gap) for gap in gaps)
        worker, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        frozen = await freeze_report(stack, session)
        coverage = frozen.coverage
        lines = {line.anchor_id: line for line in coverage.lines}
        assert len(lines) == sum(bool(row[2]) for row in segments)
        source_ids = [i for i, row in enumerate(segments) if row[2]]
        refs_by_segment = dict(zip(source_ids, map(str, lines), strict=True))
        headings: dict[str, str] = {}
        if annotation:
            assert (
                sorted(i for chapter in annotation.sections for i in chapter.segments) == source_ids
            )
            headings = {
                refs_by_segment[i]: chapter.heading
                for chapter in annotation.sections
                for i in chapter.segments
            }
        seen: list[UUID] = []
        count = 0
        while not automatic:
            async with database.session() as db:
                window = await next_window(db, session)
            if window is None:
                break
            assert count < len(lines)
            operations = []
            for key in window.anchor_ids:
                operations.append(
                    {
                        "op": "APPEND",
                        "local_key": f"a{len(seen)}",
                        "entry": {
                            "heading": headings.get(str(key), "回放摘录"),
                            "summary": lines[key].text[:200],
                            "anchor_refs": [str(key)],
                            "state": "closed",
                        },
                    }
                )
                seen.append(key)
            batch = window.replay(
                {
                    "base_version_ref": str(window.base) if window.base else None,
                    "operations": operations,
                    "continuity_notes": [],
                }
            )
            (task_id,) = await scan_revisions(worker.runtime, (batch,), include_new=True)
            status = await worker.task_worker.execute(
                task_id=task_id, dispatch_generation=1, worker_id="local-replay"
            )
            assert status == "completed:SUCCESS"
            count += 1
        assert automatic or seen == list(lines)
        # 显式摘录用于检测错序与漏段，不能当作已通过模型质量验收。
        finals = []
        sections = []
        for page in windows(coverage):
            entries = []
            for line in page:
                refs = [str(line.anchor_id)]
                entries.append(
                    {
                        "heading": headings.get(refs[0], "回放摘录"),
                        "summary": line.text[:200],
                        "anchor_refs": refs,
                        "state": "closed",
                    }
                )
                sections.append(
                    {
                        "heading": headings.get(refs[0], "回放摘录"),
                        "text": line.text[:200],
                        "kind": "creator_statement",
                        "anchor_refs": refs,
                        "evidence_refs": [],
                    }
                )
            finals.append({"entries": entries, "coverage_notes": []})
        if annotation:
            sections = [
                {
                    "heading": chapter.heading,
                    "text": chapter.text,
                    "kind": "creator_statement",
                    "anchor_refs": [refs_by_segment[i] for i in chapter.segments],
                    "evidence_refs": [],
                }
                for chapter in annotation.sections
            ]
        result = await replay_report(
            stack,
            frozen,
            finals=tuple(finals),
            report={
                "title": annotation.title if annotation else "离线逐段回查样本",
                "brief": annotation.brief if annotation else sections[0]["text"],
                "brief_anchor_refs": [refs_by_segment[i] for i in annotation.brief_segments]
                if annotation
                else sections[0]["anchor_refs"],
                "brief_evidence_refs": [],
                "sections": sections,
                "limitations": ["按离线识别稿整理的标注样本，部分语句可能识别有误。"]
                if annotation
                else ["仅供结构验证，不是模型生成的总结。"],
            },
        )
        if automatic:
            from test_analysis_pipeline import automatic_report

            await automatic_report(database, session, finals, result.report)
        assert len(result.timeline) == len(lines)
        print(
            "源分片",
            len(segments),
            "录制缺口",
            len(gaps),
            "有效行",
            len(lines),
            "增量任务",
            count,
            "重建窗口",
            len(finals),
            "转写基点",
            coverage.transcribed_bps,
            "部分完成",
            coverage.partial,
        )
        view = summary_view(result, session_id=session, content_id=coverage.content_id)
        assert len(view.citations) == len(lines)
        return view.model_dump_json()
    finally:
        await database.dispose()
