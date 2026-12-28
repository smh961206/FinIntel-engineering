"""从冻结的结果版本读取任务实际产物，不绑定当前文稿。"""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live

from finintel.db.models import (
    Content,
    Document,
    DocumentVersion,
    FinancialEntity,
    SearchChunk,
    SourceAnchor,
    Task,
    TimelineEntry,
    TranscriptSegment,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import build_task_router
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.runtime.task_context import read_task_contexts
from finintel.runtime.task_trace import _relations
from finintel.summary_phases import LOCAL_CHAPTER_NOTE

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_task_result_uses_frozen_version() -> None:
    asyncio.run(_read_frozen_version())


async def _read_frozen_version() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session = await create_live(database)
        identity = {"session_id": str(session), "content_id": str(content)}
        partial_id, summary_id = uuid4(), uuid4()
        async with database.session() as db, db.begin():
            other = uuid4()
            db.add(
                Content(id=other, creator_id=creator, kind="live", title="合成文稿", state="active")
            )
            await db.flush()
            source_doc, corrected_doc = uuid4(), uuid4()
            db.add_all(
                [
                    Document(id=source_doc, kind="raw_asr", content_id=content),
                    Document(id=corrected_doc, kind="transcript", content_id=content),
                ]
            )
            await db.flush()
            raw, corrected, latest = uuid4(), uuid4(), uuid4()
            old_text = "今日关注上证指数。" * 30
            original = "今日关注上正指数。" * 30
            db.add_all(
                [
                    DocumentVersion(
                        id=raw,
                        document_id=source_doc,
                        revision=1,
                        origin="source",
                        body=original,
                        schema_version="raw_asr.v1",
                        input_hash="raw",
                    ),
                    DocumentVersion(
                        id=corrected,
                        document_id=corrected_doc,
                        revision=1,
                        origin="ai",
                        body=old_text,
                        schema_version="transcript-correction.v1",
                        input_hash="old",
                        payload={
                            "segment": {
                                "edits": [
                                    {
                                        "original": "上正指数",
                                        "replacement": "上证指数",
                                        "reason": "术语校对",
                                        "internal": "不展示",
                                    }
                                ]
                            },
                            "proposals": {"private": "不展示"},
                        },
                    ),
                    DocumentVersion(
                        id=latest,
                        document_id=corrected_doc,
                        revision=2,
                        parent_version_id=corrected,
                        origin="human",
                        body="人工最新修改",
                        schema_version="transcript-correction.v1",
                        input_hash="new",
                    ),
                ]
            )
            await db.flush()
            current = await db.get(Document, corrected_doc)
            assert current is not None
            current.current_version_id = latest
            db.add(VersionInput(version_id=corrected, input_version_id=raw, role="raw_asr"))
            await db.flush()
            task = Task(
                id=uuid4(),
                kind="live_segment.correct",
                content_id=content,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={"result_version_ids": [str(corrected)], "accepted_edits": 1},
            )
            foreign = Task(
                id=uuid4(),
                kind=task.kind,
                content_id=other,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest=task.result_manifest,
            )
            review = Task(
                id=uuid4(),
                kind="prompt.test.topics",
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={
                    "simulated": False,
                    "prompt_review": {
                        "mode": "provider",
                        "task_code": "PT-003",
                        "sample_version_ids": [],
                        "baseline": {
                            "valid": True,
                            "output": {"operations": []},
                            "reason": None,
                            "elapsed_ms": 4382,
                            "model": "deepseek-flash",
                            "agent_run_id": None,
                            "input_tokens": 3795,
                            "output_tokens": 176,
                            "cost_cny": "0.00899800",
                            "cost_unknown": False,
                        },
                        "candidate": {
                            "valid": True,
                            "output": {"operations": []},
                            "reason": None,
                            "elapsed_ms": 2279,
                            "model": "deepseek-flash",
                            "agent_run_id": None,
                            "input_tokens": 4090,
                            "output_tokens": 144,
                            "cost_cny": "0.00933200",
                            "cost_unknown": False,
                        },
                        "safe_to_review": True,
                    },
                },
            )
            db.add(review)
            reading_doc, timeline_doc = uuid4(), uuid4()
            db.add_all(
                [
                    Document(id=reading_doc, kind="transcript", content_id=content),
                    Document(id=timeline_doc, kind="timeline", content_id=content),
                ]
            )
            await db.flush()
            reading_version, timeline_version = uuid4(), uuid4()
            db.add_all(
                [
                    DocumentVersion(
                        id=reading_version,
                        document_id=reading_doc,
                        revision=1,
                        origin="ai",
                        body="",
                        schema_version="transcript-reading.v1",
                        input_hash="reading",
                        payload={
                            "annotations": {
                                "segment-1": {
                                    "sentence_ends": [10, 20],
                                    "paragraph_ends": [20],
                                }
                            }
                        },
                    ),
                    DocumentVersion(
                        id=timeline_version,
                        document_id=timeline_doc,
                        revision=1,
                        origin="ai",
                        body="",
                        schema_version="timeline-live-v1",
                        input_hash="timeline",
                        payload={},
                    ),
                ]
            )
            await db.flush()
            db.add(
                TimelineEntry(
                    timeline_version_id=timeline_version,
                    entry_key=uuid4(),
                    position=0,
                    part_no=1,
                    start_ms=60000,
                    end_ms=120000,
                    heading="大盘观察",
                    summary="指数午后回升。",
                    state="closed",
                )
            )
            entity = FinancialEntity(
                kind="index", namespace="fixture", external_key="000001", name="上证指数"
            )
            db.add(entity)
            await db.flush()
            reading_task = Task(
                id=uuid4(),
                kind="transcript.reading_layout",
                content_id=content,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={"result_version_ids": [str(reading_version)]},
            )
            timeline_task = Task(
                id=uuid4(),
                kind="live.topics",
                content_id=content,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={"result_version_ids": [str(timeline_version)]},
            )
            entity_task = Task(
                id=uuid4(),
                kind="live_segment.classify_entities",
                content_id=content,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={
                    "semantic_inputs": {"sample": {"corrected_version_id": str(corrected)}}
                },
                result_manifest={"entity_ids": [str(entity.id)]},
            )
            report_doc = uuid4()
            db.add(Document(id=report_doc, kind="report", content_id=content))
            await db.flush()
            partial_version = uuid4()
            db.add(
                DocumentVersion(
                    id=partial_version,
                    document_id=report_doc,
                    revision=1,
                    origin="ai",
                    body="直播摘录（部分报告）\n\n只覆盖开头",
                    schema_version="live-partial-offline-v1",
                    input_hash="partial",
                    payload={
                        "task_id": str(partial_id),
                        "report": {
                            "title": "直播摘录（部分报告）",
                            "brief": "只覆盖开头",
                            "limitations": ["其余范围尚未覆盖"],
                        },
                        "coverage": {
                            **identity,
                            "duration_ms": 3000,
                            "transcribed_bps": 3333,
                            "corrected_bps": 0,
                            "gaps": [{"reason": "DISCONNECT"}],
                        },
                    },
                )
            )
            await db.flush()
            partial_task = Task(
                id=partial_id,
                kind="live.partial_report",
                content_id=content,
                state="PARTIAL_SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={"semantic_inputs": {**identity, "digest": "partial"}},
                result_manifest={"result_version_ids": [str(partial_version)], "simulated": True},
            )
            summary_version = uuid4()
            db.add(
                DocumentVersion(
                    id=summary_version,
                    document_id=report_doc,
                    revision=2,
                    parent_version_id=partial_version,
                    origin="ai",
                    body="下播总结",
                    schema_version="transcript_final_v1",
                    input_hash="summary",
                    payload={
                        "task_id": str(summary_id),
                        "view": {**identity, "title": "整场", "brief": "原文摘要"},
                        "limitations": [LOCAL_CHAPTER_NOTE, "未登记信息"],
                        "coverage": {**identity, "partial": True},
                    },
                )
            )
            await db.flush()
            summary_task = Task(
                id=summary_id,
                kind="live.summary",
                content_id=content,
                state="PARTIAL_SUCCESS",
                input_manifest={
                    "semantic_inputs": {**identity, "digest": "summary", "summary_stage": "detail"}
                },
                result_manifest={"result_version_ids": [str(summary_version)]},
            )
            for detail_mode in (False, True):
                summary = (await read_task_contexts(db, [summary_task], detail=detail_mode))[
                    summary_task.id
                ]
                assert summary.result_preview == "原文摘要"
                assert summary.scope == "详述 · 汇编与发布 · 部分分章使用本地摘录 · 材料覆盖不完整"
            anchor = SourceAnchor(
                source_version_id=raw,
                part_no=1,
                start_ms=0,
                end_ms=1000,
                precision="segment",
                quote_text="今日关注上证指数。",
            )
            db.add(anchor)
            await db.flush()
            db.add_all(
                [
                    SearchChunk(
                        version_id=partial_version,
                        anchor_id=anchor.id,
                        chunk_no=0,
                        body="只覆盖开头",
                        segmented_text="只 覆盖 盖开 开头",
                        index_revision="live-partial-text-v1",
                    ),
                    SearchChunk(
                        version_id=partial_version,
                        anchor_id=None,
                        chunk_no=1,
                        body="其余范围尚未覆盖",
                        segmented_text="其余 范围 尚未 覆盖",
                        index_revision="live-partial-text-v1",
                    ),
                ]
            )
            index_task = Task(
                id=uuid4(),
                kind="live.partial_report.index",
                content_id=content,
                state="SUCCESS",
                idempotency_key=str(uuid4()),
                input_manifest={
                    "semantic_inputs": {
                        "version_id": str(partial_version),
                        "index_revision": "live-partial-text-v1",
                    }
                },
                result_manifest={
                    "version_id": str(partial_version),
                    "index_revision": "live-partial-text-v1",
                    "chunk_count": 2,
                },
            )
            db.add_all([task, reading_task, timeline_task, entity_task, partial_task, index_task])
            await db.flush()
            list_contexts = await read_task_contexts(db, [task, foreign, review])
            listed = list_contexts[task.id]
            assert listed.result_preview == old_text[:160] + "…"
            assert listed.result_detail is None
            assert list_contexts[foreign.id].result_preview is None
            assert list_contexts[review.id].review_detail is None
            detail = (await read_task_contexts(db, [task], detail=True))[task.id].result_detail
            assert detail is not None
            assert detail.version_id == corrected
            assert detail.text == old_text
            assert detail.source_text == original
            assert detail.correction_versions
            assert detail.correction_versions.source_id == raw
            assert detail.correction_versions.source_revision == 1
            assert detail.correction_versions.result_revision == 1
            assert detail.correction_versions.result_status == "human"
            assert detail.edits is not None
            assert [edit.model_dump() for edit in detail.edits] == [
                {"original": "上正指数", "replacement": "上证指数", "reason": "术语校对"}
            ]
            review_detail = (await read_task_contexts(db, [review], detail=True))[
                review.id
            ].review_detail
            assert review_detail is not None
            assert review_detail.safe_to_review is True
            assert review_detail.candidate.output == {"operations": []}
            registered = await read_task_contexts(
                db, [reading_task, timeline_task, entity_task], detail=True
            )
            reading = registered[reading_task.id].result_detail
            assert reading is not None
            assert reading.brief == "形成 2 个句子断点、1 个段落断点"
            timeline = registered[timeline_task.id].result_detail
            assert timeline is not None
            assert timeline.brief == "本次登记版本包含 1 个主题节点"
            assert timeline.sections is not None
            assert timeline.sections[0].heading == "00:01:00–00:02:00 · 大盘观察"
            assert timeline.sections[0].text == "指数午后回升。"
            entities = registered[entity_task.id].result_detail
            assert entities is not None
            assert entities.brief == "1 个实体提及"
            assert entities.sections is not None
            assert entities.sections[0].model_dump() == {"heading": "上证指数", "text": "index"}
            auxiliary = await read_task_contexts(db, [partial_task, index_task], detail=True)
            partial = auxiliary[partial_task.id]
            assert partial.result_preview == "只覆盖开头"
            assert partial.result_detail is not None
            assert partial.result_detail.title == "直播摘录（部分报告）"
            assert (
                partial.result_detail.brief == "转录覆盖 33.33%；校对覆盖 0.00%；存在 1 条缺失记录"
            )
            assert partial.result_detail.text == "直播摘录（部分报告）\n\n只覆盖开头"
            indexed = auxiliary[index_task.id]
            assert indexed.result_summary == "已建立 2 个分块，其中 1 个关联原文"
            assert indexed.result_preview == indexed.result_summary
            assert indexed.scope == "第 1 版阶段报告"
            assert indexed.result_detail is not None
            assert indexed.result_detail.brief == indexed.result_summary
            assert indexed.result_detail.sections is not None
            assert indexed.result_detail.sections[0].model_dump() == {
                "heading": "索引来源",
                "text": "第 1 版阶段报告",
            }
            listed_auxiliary = await read_task_contexts(db, [partial_task, index_task])
            assert listed_auxiliary[index_task.id].scope == "第 1 版阶段报告"
            assert listed_auxiliary[index_task.id].result_detail is None
            entity_relations = (await _relations(db, entity_task.id, 20, None)).items
            assert any(
                getattr(item, "relation", None) == "upstream"
                and getattr(item, "business_role", None) == "source_corrections"
                for item in entity_relations
            )
            partial_relations = (await _relations(db, partial_task.id, 20, None)).items
            assert any(
                getattr(item, "relation", None) == "downstream"
                and getattr(item, "business_role", None) == "report_index"
                for item in partial_relations
            )
            index_relations = (await _relations(db, index_task.id, 20, None)).items
            assert any(
                getattr(item, "relation", None) == "upstream"
                and getattr(item, "business_role", None) == "source_report"
                for item in index_relations
            )
    finally:
        await database.dispose()


@pytest.mark.parametrize("kind", ["live.summary", "live.partial_report"])
def test_report_projection_requires_matching_owner(kind: str) -> None:
    asyncio.run(_check_report_owner(kind))


async def _check_report_owner(kind: str) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        _, other, foreign = await create_live(database)
        summary = kind == "live.summary"
        schema = "transcript_final_v1" if summary else "live-partial-offline-v1"
        cases = [
            "ok",
            "document",
            "task",
            "session",
            "coverage",
            "content",
            "digest",
            "missing",
            "complete",
            "multi",
            "invalid",
            "coherent_foreign",
        ]
        if summary:
            cases.extend(["view", "publisher"])
        tasks = {}
        async with database.session_factory.begin() as db:
            for case in cases:
                job, version = uuid4(), uuid4()
                tasks[case] = job
                doc = Document(
                    id=uuid4(), kind="report", content_id=other if case == "document" else content
                )
                db.add(doc)
                await db.flush()
                spec = {
                    "session_id": str(
                        foreign if case in ("session", "coherent_foreign") else session
                    ),
                    "digest": "frozen",
                }
                identity = {"session_id": str(session), "content_id": str(content)}
                coverage = {
                    "session_id": str(
                        foreign if case in ("coverage", "coherent_foreign") else session
                    ),
                    "content_id": str(other if case == "content" else content),
                    "partial": case != "complete",
                    "gaps": []
                    if case == "complete"
                    else [{"reason": "AUDIO_MISSING", "start_ms": 4, "end_ms": 8}],
                }
                if case == "missing":
                    del coverage["session_id"]
                preview = {"title": "标题", "brief": "摘要"}
                payload = {
                    "task_id": str(uuid4() if case == "task" else job),
                    "coverage": coverage,
                    "view" if summary else "report": {
                        **identity,
                        **preview,
                        "session_id": str(
                            foreign if case in ("view", "coherent_foreign") else session
                        ),
                        "task_id": str(uuid4()) if case == "publisher" else None,
                    }
                    if summary
                    else preview,
                }
                db.add(
                    DocumentVersion(
                        id=version,
                        document_id=doc.id,
                        revision=1,
                        origin="ai",
                        body="正文",
                        schema_version=schema,
                        input_hash="other" if case == "digest" else "frozen",
                        payload=payload,
                    )
                )
                versions = [str(version)]
                if case == "multi":
                    versions.append(str(uuid4()))
                if case == "invalid":
                    versions = ["invalid"]
                db.add(
                    Task(
                        id=job,
                        kind=kind,
                        content_id=content,
                        state="PARTIAL_SUCCESS",
                        idempotency_key=str(job),
                        input_manifest={"semantic_inputs": spec},
                        result_manifest={"result_version_ids": versions, "output": preview},
                    )
                )

        async def allow() -> None:
            pass

        app = FastAPI()
        runtime = TaskRuntime(database, limits=load_runtime_config().queues.limits)
        app.include_router(build_task_router(runtime, require_session=allow, require_csrf=allow))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            page = await client.get("/tasks", params={"live_session_id": str(session)})
            assert page.status_code == 200
            items = {item["id"]: item["context"] for item in page.json()["items"]}
            leaked = []
            for case, key in tasks.items():
                response = await client.get(f"/tasks/{key}")
                assert response.status_code == 200
                detail = response.json()
                contexts = [items[str(key)], detail["context"]]
                if case in ("ok", "complete"):
                    assert all(ctx["result_preview"] == "摘要" for ctx in contexts)
                    assert detail["context"]["result_detail"]["text"]
                    if case == "complete":
                        assert detail["outcome"]["coverage_state"] == "COMPLETE"
                        assert not detail["outcome"]["coverage_gaps"]
                        continue
                    assert detail["outcome"]["coverage_state"] == "PARTIAL"
                    assert detail["outcome"]["coverage_gaps"][0]["reason"] == "AUDIO_MISSING"
                else:
                    if detail["outcome"] is not None:
                        leaked.append((case, "coverage"))
                    if any(
                        ctx["result_preview"] or ctx["result_detail"] or ctx["result_summary"]
                        for ctx in contexts
                    ):
                        leaked.append((case, "preview"))
            assert not leaked, leaked
    finally:
        await database.dispose()


def test_correction_input_identity() -> None:
    asyncio.run(_correction_input_identity())


async def _correction_input_identity() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, _ = await create_live(database)
        _, other, _ = await create_live(database)
        async with database.session_factory.begin() as db:
            raw_doc = Document(kind="raw_asr", content_id=content)
            result_doc = Document(kind="transcript", content_id=content)
            foreign_doc = Document(kind="raw_asr", content_id=other)
            db.add_all([raw_doc, result_doc, foreign_doc])
            await db.flush()
            line = TranscriptSegment(
                content_id=content,
                sequence_no=0,
                start_ms=0,
                end_ms=3000,
                precision="SEGMENT",
                raw_document_id=raw_doc.id,
                corrected_document_id=result_doc.id,
            )
            db.add(line)
            await db.flush()
            raw = DocumentVersion(
                document_id=raw_doc.id,
                revision=1,
                origin="source",
                body="😀中心，中心",
                schema_version="raw_asr.v1",
                input_hash="one",
            )
            foreign = DocumentVersion(
                document_id=foreign_doc.id,
                revision=1,
                origin="source",
                body="其它场次",
                schema_version="raw_asr.v1",
                input_hash="other",
            )
            output = DocumentVersion(
                document_id=result_doc.id,
                revision=1,
                origin="ai",
                body="😀中心，中芯",
                schema_version="transcript-correction.v1",
                input_hash="result",
                payload={
                    "segment": {
                        "segment_ref": str(line.id),
                        "corrected_text": "😀中心，中芯",
                        "edits": [
                            {
                                "kind": "term",
                                "original": "中心",
                                "replacement": "中芯",
                                "reason": "第二处是公司",
                                "start": 4,
                                "end": 6,
                            }
                        ],
                    }
                },
            )
            db.add_all([raw, foreign, output])
            await db.flush()
            newer = DocumentVersion(
                document_id=raw_doc.id,
                revision=2,
                origin="source",
                parent_version_id=raw.id,
                body="新转写",
                schema_version="raw_asr.v1",
                input_hash="new",
            )
            db.add(newer)
            await db.flush()
            raw_doc.current_version_id = newer.id
            result_doc.current_version_id = output.id
            db.add(VersionInput(version_id=output.id, input_version_id=raw.id, role="raw_asr"))
            spec = {"segment_id": str(line.id), "raw_version_id": str(raw.id)}

            def make_task(values: dict[str, str]) -> Task:
                return Task(
                    id=uuid4(),
                    kind="live_segment.correct",
                    content_id=content,
                    state="SUCCESS",
                    idempotency_key=str(uuid4()),
                    input_manifest={"semantic_inputs": values},
                    result_manifest={"result_version_ids": [str(output.id)], "accepted_edits": 1},
                )

            valid = make_task(spec)
            mismatch = make_task({**spec, "raw_version_id": str(newer.id)})
            wrong = make_task({**spec, "segment_id": str(uuid4())})
            db.add_all([valid, mismatch, wrong])
            await db.flush()
            contexts = await read_task_contexts(db, [valid, mismatch, wrong], detail=True)
            detail = contexts[valid.id].result_detail
            assert detail
            assert detail.correction_versions
            assert detail.edits
            assert detail.correction_versions.source_id == raw.id
            assert detail.correction_versions.result_status == "current"
            assert detail.source_text == raw.body
            assert detail.edits[0].start == 4
            assert detail.edits[0].end == 6
            assert contexts[wrong.id].result_detail is None
            assert contexts[wrong.id].result_preview is None
            bad = contexts[mismatch.id].result_detail
            assert bad
            assert bad.correction_versions
            assert bad.correction_versions.source_id is None
            assert bad.source_text is None
            assert bad.edits is None
            db.add(VersionInput(version_id=output.id, input_version_id=foreign.id, role="raw_asr"))
            await db.flush()
            ambiguous = (await read_task_contexts(db, [valid], detail=True))[valid.id].result_detail
            assert ambiguous
            assert ambiguous.correction_versions
            assert ambiguous.correction_versions.source_id is None
            assert ambiguous.source_text is None
            assert ambiguous.edits is None
            assert ambiguous.text == output.body
    finally:
        await database.dispose()
