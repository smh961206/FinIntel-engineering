"""仅通过隔离 PG17 的应用测试 DSN 核对历史投影。全部合成，事务不提交。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import aliased

from finintel.db.models import (
    Content,
    Creator,
    Document,
    DocumentVersion,
    LiveSession,
    PlatformAccount,
    Report,
    Task,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import read_task_contexts
from finintel.runtime.task_delivery import delivery_state, read_delivery
from finintel.runtime.task_filters import TaskFilters, scope_counts
from finintel.runtime.task_paging import task_page
from finintel.timeline.coverage import Coverage
from finintel.timeline.summary_view import published_summary

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要 M004 隔离 PG17"),
]


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_delivery_projection_and_recovery_pg(platform: str) -> None:
    asyncio.run(_check(platform))


async def _check(platform: str) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with database.session() as db:
            creator, content, doc_id, session = (uuid4() for _ in range(4))
            db.add(Creator(id=creator, name="交付状态测试"))
            await db.flush()
            db.add(
                Content(
                    id=content, creator_id=creator, kind="live", title="合成直播", state="active"
                )
            )
            await db.flush()
            account = uuid4()
            db.add(
                PlatformAccount(
                    id=account,
                    creator_id=creator,
                    platform=platform,
                    external_uid=str(account.int),
                    live_enabled=False,
                )
            )
            await db.flush()
            now = datetime.now(UTC)
            db.add(
                LiveSession(
                    id=session,
                    content_id=content,
                    creator_id=creator,
                    account_id=account,
                    room_id="123",
                    platform_state="OFFLINE",
                    state="CLOSED",
                    detected_at=now,
                    clock_origin_at=now,
                    ended_at=now,
                )
            )
            doc = Document(id=doc_id, kind="report", content_id=content)
            db.add(doc)
            await db.flush()
            schema = "transcript_final_v1"
            db.add(
                Report(
                    document_id=doc_id,
                    content_id=content,
                    kind="live_transcript",
                    report_key=f"{schema}:{session}",
                )
            )
            now = datetime.now(UTC)
            spec = {"session_id": str(session), "digest": "frozen", "code": "PT-010", "base": None}
            tasks: list[Task] = []

            def add(
                result: dict[str, Any],
                *,
                state: str = "PARTIAL_SUCCESS",
                kind: str = "live.summary",
                **fields: Any,
            ) -> Task:
                task = Task(
                    id=uuid4(),
                    kind=kind,
                    content_id=content,
                    state=state,
                    created_at=now + timedelta(microseconds=len(tasks)),
                    idempotency_key=str(uuid4()),
                    input_manifest={
                        "scope_key": str(session),
                        "external_side_effects": False,
                        "semantic_inputs": {**spec, **fields},
                    },
                    result_manifest=result,
                )
                tasks.append(task)
                db.add(task)
                return task

            failed = add({}, state="FAILED", summary_stage="chapters")
            unrelated = add({}, state="FAILED", digest="different")
            refs = [str(uuid4()), str(uuid4())]
            outputs = [
                {
                    "title": "逐字稿摘录",
                    "brief": "原文摘录：正文",
                    "sections": [{"heading": "逐字稿原文", "text": "正文", "anchor_refs": [ref]}],
                }
                for ref in refs
            ]

            def chapters(second: int) -> Task:
                steps = {
                    f"chapter_page:{i}": {"local": True, "digest": "frozen", "output": output}
                    for i, output in zip((0, second), outputs, strict=True)
                }
                return add(
                    {
                        "workflows": {"summary-v1": {"steps": steps, "inflight": []}},
                        "source_task_id": str(failed.id),
                        "chapters": outputs,
                        "output": outputs[0],
                    },
                    recovered_from_task_id=str(failed.id),
                    summary_stage="chapters",
                )

            full = chapters(1)
            missing = chapters(2)
            version_id = uuid4()
            publisher = add({"result_version_ids": [str(version_id)]}, summary_stage="detail")
            add({"result_version_ids": [str(version_id)]}, summary_stage="detail")
            add({"result_version_ids": ["broken"]})
            add({}, kind="transcript.pause_check")
            add({"empty_recovery": "still_empty"}, kind="live_segment.asr")
            side = {
                "cost_unknown": False,
                "valid": False,
                "output": {"text": "校验未通过的输出"},
                "cost_cny": "0.0001",
                "reason": "校验失败",
                "model": "fixture",
                "elapsed_ms": 3,
            }
            review: dict[str, Any] = {
                "mode": "provider",
                "task_code": "PT-010",
                "sample_version_ids": [str(uuid4())],
                "baseline": {**side, "agent_run_id": str(uuid4())},
                "candidate": {**side, "agent_run_id": str(uuid4())},
                "safe_to_review": False,
            }
            assessed = add({"prompt_review": review}, kind="prompt.test.summary")
            add(
                {"prompt_review": review, "side_effect_state": "unknown"},
                kind="prompt.test.summary",
            )
            add({"prompt_review": review}, kind="prompt.test.summary", state="RUNNING")
            subject = {"content_id": str(content), "session_id": str(session)}
            lines = [
                {
                    "anchor_id": ref,
                    "raw_version_id": str(uuid4()),
                    "corrected_version_id": None,
                    "start_ms": 0,
                    "end_ms": 100,
                    "precision": "segment",
                    "raw_text": "正文",
                    "text": "正文",
                }
                for ref in refs
            ]
            block = {"heading": "观点", "text": "已交付", "anchor_ids": refs}
            view = {
                **subject,
                "version": "v1",
                "simulated": False,
                "partial": True,
                "title": "早间",
                "brief": block,
                "sections": [block],
                "citations": lines,
                "limitations": [],
                "gaps": [],
                "transcribed_bps": 9000,
            }
            coverage = Coverage.model_validate(
                {
                    **subject,
                    "partial": True,
                    "lines": lines,
                    "ended_at": now,
                    "sealed_at": now,
                    "duration_ms": 200,
                    "audio_ms": 200,
                    "transcribed_ms": 180,
                    "corrected_ms": 0,
                    "audio_bps": 10000,
                    "transcribed_bps": 9000,
                    "corrected_bps": 0,
                    "gaps": [],
                }
            ).model_dump(mode="json")
            payload = {
                "task_id": str(publisher.id),
                "simulated": False,
                "coverage": coverage,
                "view": view,
            }
            assert published_summary(payload).task_id == publisher.id
            db.add(
                DocumentVersion(
                    id=version_id,
                    document_id=doc_id,
                    revision=1,
                    origin="ai",
                    schema_version=schema,
                    input_hash="frozen",
                    body="已交付",
                    payload=payload,
                )
            )
            await db.flush()
            newer = uuid4()
            blank = add(
                {"result_version_ids": [str(newer)]},
                digest="another",
                summary_stage="detail",
                base=str(version_id),
            )
            db.add(
                DocumentVersion(
                    id=newer,
                    document_id=doc_id,
                    parent_version_id=version_id,
                    revision=2,
                    origin="ai",
                    schema_version=schema,
                    input_hash="another",
                    payload={
                        "task_id": str(blank.id),
                        "simulated": False,
                        "coverage": coverage,
                        "view": {**view, "sections": []},
                    },
                )
            )
            await db.flush()
            doc.current_version_id = newer
            await db.flush()

            delivered, recovered = await read_delivery(db, tasks)
            assert delivered == {publisher.id, full.id, assessed.id}
            assert recovered == {failed.id}
            alias = aliased(Task)
            ready = select(alias.id).where(
                alias.content_id == content, delivery_state(alias) == "SUCCESS"
            )
            assert set(await db.scalars(ready)) == delivered
            filters = TaskFilters(include_summary=True)
            query = filters.query().where(Task.content_id == content)
            _, total, counts = await scope_counts(db, query, filters)
            assert total == len(tasks)
            assert counts is not None
            assert counts.partial == 7
            assert counts.attention == 1
            success = TaskFilters(state=TaskState.SUCCESS).query().where(Task.content_id == content)
            rows, cursor = await task_page(db, success, "state", None, 20)
            assert cursor is None
            assert {row.id for row in rows} == delivered
            pending = TaskFilters(unrecovered=True).query().where(Task.content_id == content)
            assert list(await db.scalars(pending)) == [unrelated]
            contexts = await read_task_contexts(
                db, tasks, detail=True, delivered=delivered, recovered=recovered
            )
            assert contexts[full.id].scope == "分章整理 · 已处理 2/2 页 · 本地摘录"
            assert contexts[missing.id].scope == "分章整理 · 已处理 2 页 · 本地摘录"
            assert contexts[full.id].result_preview is None
            detail = contexts[full.id].result_detail
            assert detail is not None
            assert detail.text.count("正文") == 1
            assert contexts[failed.id].scope
            assert "已恢复" in str(contexts[failed.id].scope)
            assert contexts[assessed.id].result_summary == "评测已完成，校验未通过"
            assert publisher.state == "PARTIAL_SUCCESS"

            def topic(state: str, digest: str, **fields: Any) -> Task:
                return add(
                    {}, state=state, kind="live.topics", code="PT-003", digest=digest, **fields
                )

            old = topic("FAILED", "one")
            different = topic("FAILED", "two")
            excerpt = topic("FAILED", "three")
            topic("SUCCESS", "one")
            topic("SUCCESS", "four", excerpt_after=str(excerpt.id))
            await db.flush()
            _, fixed = await read_delivery(db, [old, different, excerpt])
            assert fixed == {old.id, excerpt.id}
            assert set(await db.scalars(pending)) == {unrelated, different}
            assert not db.dirty

            # 已冻结版本不可更新。每项损坏都建一份独立历史版本，对照正式读取入口。
            legacy = {**coverage}
            legacy.pop("no_speech_ms")
            empty_line = [{**lines[0], "text": "\t "}, lines[1]]
            incomplete = {**lines[0]}
            incomplete.pop("raw_version_id")
            placeholder = {**block, "text": " 此段含未匹配的数字，请查看下方引用。 "}
            damaged = [
                ({**coverage, "transcribed_bps": 10000}, view),
                (
                    {
                        **coverage,
                        "gaps": [
                            {"start_ms": 0, "end_ms": 20, "reason": "缺口", "precision": "segment"}
                        ],
                    },
                    view,
                ),
                ({**coverage, "lines": lines + lines[:1]}, view),
                ({**coverage, "lines": {}}, view),
                ({**coverage, "lines": empty_line}, {**view, "citations": empty_line}),
                (coverage, {**view, "citations": lines + lines[:1]}),
                (coverage, {**view, "citations": [incomplete, lines[1]]}),
                (coverage, {**view, "brief": {**block, "text": "\n"}}),
                (coverage, {**view, "sections": [placeholder]}),
            ]
            historical: list[Task] = []
            for revision, (snapshot, reading) in enumerate([(legacy, view), *damaged], 3):
                vid, digest = uuid4(), f"history-{revision}"
                owner = add(
                    {"result_version_ids": [str(vid)]}, digest=digest, summary_stage="detail"
                )
                historical.append(owner)
                frozen = {
                    **payload,
                    "task_id": str(owner.id),
                    "coverage": snapshot,
                    "view": reading,
                }
                if snapshot is legacy:
                    assert published_summary(frozen).task_id == owner.id
                else:
                    with pytest.raises(
                        ValueError, match=r"正文|引用|冻结逐字稿|Coverage|LiveTranscriptSummary"
                    ):
                        published_summary(frozen)
                db.add(
                    DocumentVersion(
                        id=vid,
                        document_id=doc_id,
                        revision=revision,
                        origin="ai",
                        schema_version=schema,
                        input_hash=digest,
                        body="已交付",
                        payload=frozen,
                    )
                )
            for change in (
                {"baseline": {**review["baseline"], "output": None}},
                {"candidate": {**review["candidate"], "output": {}, "valid": True}},
                {"candidate": {**review["candidate"], "output": None, "reason": "未调用"}},
                {"candidate": {**review["candidate"], "cost_unknown": True}},
                {"candidate": {**review["candidate"], "cost_cny": None}},
                {"candidate": review["baseline"]},
            ):
                historical.append(
                    add({"prompt_review": {**review, **change}}, kind="prompt.test.summary")
                )
            await db.flush()
            assert await read_delivery(db, historical) == ({historical[0].id}, set())
            await db.rollback()
    finally:
        await database.dispose()
