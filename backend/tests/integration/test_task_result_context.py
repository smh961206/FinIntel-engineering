"""从冻结的结果版本读取任务实际产物，不绑定当前文稿。"""

import asyncio
import os
from uuid import uuid4

import pytest

from finintel.db.models import (
    Content,
    Creator,
    Document,
    DocumentVersion,
    FinancialEntity,
    Task,
    TimelineEntry,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.task_context import read_task_contexts

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_task_result_uses_frozen_version() -> None:
    asyncio.run(_read_frozen_version())


async def _read_frozen_version() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with database.session() as db, db.begin():
            creator, content, other = uuid4(), uuid4(), uuid4()
            db.add(Creator(id=creator, name="任务产出测试"))
            await db.flush()
            db.add_all(
                [
                    Content(
                        id=key, creator_id=creator, kind="live", title="合成文稿", state="active"
                    )
                    for key in (content, other)
                ]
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
                input_manifest={},
                result_manifest={"entity_ids": [str(entity.id)]},
            )
            db.add_all([reading_task, timeline_task, entity_task])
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
            assert entities.brief == "已登记 1 个实体关联"
            assert entities.sections is not None
            assert entities.sections[0].model_dump() == {"heading": "上证指数", "text": "index"}
    finally:
        await database.dispose()
