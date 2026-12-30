"""仅通过隔离 PG17 的应用测试 DSN 核对历史投影。全部合成，事务不提交。"""

import asyncio
import os
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.ai.models import ASRResponse
from finintel.db.models import (
    AgentRun,
    AuditLog,
    BudgetPeriod,
    Content,
    Creator,
    Document,
    DocumentVersion,
    LiveSession,
    PlatformAccount,
    Report,
    SourceAnchor,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
    VersionCitation,
    VersionInput,
    WorkflowRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_health import stage_health
from finintel.runtime.api import _attempt_dto
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import read_task_contexts
from finintel.runtime.task_delivery import (
    delivery_state,
    read_delivery,
    read_detail_delivery,
    recovered_failure_clause,
)
from finintel.runtime.task_filters import TaskFilters, TaskScope, live_metric_clause, scope_counts
from finintel.runtime.task_paging import task_page
from finintel.timeline.coverage import Coverage, verified_empty_asr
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

            flow = WorkflowRun(
                workflow_key="test-summary",
                workflow_version="1",
                scope_key=str(session),
                run_key=str(uuid4()),
                state="RUNNING",
            )
            db.add(flow)
            await db.flush()
            failed = add({}, state="FAILED", summary_stage="chapters")
            failed.workflow_run_id = flow.id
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

            def chapters(second: int, extra_ref: str | None = None) -> Task:
                page_outputs: list[dict[str, Any]] = deepcopy(outputs)
                if extra_ref:
                    page_outputs[1]["sections"].append(
                        {"heading": "补充", "text": "补充说明", "anchor_refs": [extra_ref]}
                    )
                steps = {
                    f"chapter_page:{i}": {"local": True, "digest": "frozen", "output": output}
                    for i, output in zip((0, second), page_outputs, strict=True)
                }
                return add(
                    {
                        "workflows": {"summary-v1": {"steps": steps, "inflight": []}},
                        "source_task_id": str(failed.id),
                        "chapters": page_outputs,
                        "output": page_outputs[0],
                    },
                    recovered_from_task_id=str(failed.id),
                    summary_stage="chapters",
                )

            full = chapters(1)
            missing = chapters(2)
            version_id = uuid4()
            publisher = add({"result_version_ids": [str(version_id)]}, summary_stage="detail")
            publisher.workflow_run_id = flow.id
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
            uncertain_review = add(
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
            _, fixed_ids, successor = await read_detail_delivery(db, failed)
            assert fixed_ids == {failed.id}
            assert successor == publisher.id
            assert await read_detail_delivery(db, unrelated) == (set(), set(), None)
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
            # 统计复用同一批证据，不能因后继在别页而遗漏，也不能返回其他页的 ID。
            for current in (tasks, tasks[::2], tasks[1::2], []):
                size, summary, done, restored = await TaskScope(query, filters).counts(db, current)
                assert (size, summary) == (total, counts)
                assert (done, restored) == await read_delivery(db, current)
            from finintel.runtime.task_filters import focus_clauses

            assert counts.attention == 2
            assert counts.reconciling == counts.unresolved == 1
            assert set(
                await db.scalars(
                    select(Task.id).where(
                        Task.content_id == content, focus_clauses(now)["attention"]
                    )
                )
            ) == {unrelated.id, uncertain_review.id}
            success = TaskFilters(state=TaskState.SUCCESS).query().where(Task.content_id == content)
            rows, cursor = await task_page(db, success, "state", None, 20)
            assert cursor is None
            assert {row.id for row in rows} == delivered
            pending = TaskFilters(unrecovered=True).query().where(Task.content_id == content)
            assert list(await db.scalars(pending)) == [unrelated]
            contexts = await read_task_contexts(
                db,
                tasks,
                detail=True,
                delivered=delivered,
                recovered=recovered,
                recovery_targets={failed.id: successor},
            )
            assert contexts[full.id].scope == "分章整理 · 已处理 2/2 页 · 本地摘录"
            assert contexts[missing.id].scope == "分章整理 · 已处理 2 页 · 本地摘录"
            assert contexts[full.id].result_preview is None
            detail = contexts[full.id].result_detail
            assert detail is not None
            assert detail.text.count("正文") == 1
            assert contexts[failed.id].recovery_task_id == publisher.id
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
            first_success = topic("SUCCESS", "one")
            topic("SUCCESS", "four", excerpt_after=str(excerpt.id))
            await db.flush()
            _, fixed = await read_delivery(db, [old, different, excerpt])
            assert fixed == {old.id, excerpt.id}
            assert await read_detail_delivery(db, old) == (set(), {old.id}, first_success.id)
            assert await read_detail_delivery(db, different) == (set(), set(), None)
            assert set(await db.scalars(pending)) == {unrelated, different}
            assert not db.dirty
            for number in range(1, 29):
                db.add(
                    TaskAttempt(
                        task_id=first_success.id,
                        attempt_no=number,
                        fence=number,
                        state="SUCCEEDED" if number == 28 else "FAILED",
                        error=None
                        if number == 28
                        else {
                            "code": "ANALYSIS_FAILED" if number < 26 else "private error",
                            "message": "不公开",
                        },
                        ended_at=now + timedelta(seconds=number),
                    )
                )
            await db.flush()
            history = (await read_task_contexts(db, [first_success], detail=True))[
                first_success.id
            ].issue_history
            assert history
            assert history.retry_succeeded
            assert history.failure_count == 27
            assert history.groups
            assert [row.count for row in history.groups] == [1, 1, 25]
            assert history.groups[-1].first_at == now + timedelta(seconds=1)
            assert history.groups[-1].last_at == now + timedelta(seconds=25)
            assert "private" not in history.model_dump_json()
            assert "不公开" not in history.model_dump_json()
            listed_history = (
                await read_task_contexts(db, [first_success], repeated={first_success.id})
            )[first_success.id].issue_history
            assert listed_history
            assert listed_history.groups is None
            assert listed_history.retry_succeeded

            # 等待预算、手动暂停及取消均非失败。相同错误码的失联和失败也不能合并。
            resumed = topic("SUCCESS", "resume")
            interrupted = topic("SUCCESS", "interrupted")
            for owner, states in (
                (resumed, ("ABORTED", "ABORTED", "CANCELLED", "SUCCEEDED")),
                (interrupted, ("LOST", "FAILED", "SUCCEEDED")),
            ):
                for number, value in enumerate(states, 1):
                    db.add(
                        TaskAttempt(
                            task_id=owner.id,
                            attempt_no=number,
                            fence=number,
                            state=value,
                            error={"code": "TIMEOUT"} if value in ("LOST", "FAILED") else None,
                            ended_at=now if value != "LOST" else None,
                        )
                    )
            await db.flush()
            details = await read_task_contexts(db, [resumed, interrupted], detail=True)
            assert details[resumed.id].issue_history is None
            interrupted_history = details[interrupted.id].issue_history
            assert interrupted_history
            assert interrupted_history.retry_succeeded
            assert interrupted_history.groups
            assert [(g.state, g.first_at) for g in interrupted_history.groups] == [
                ("FAILED", now),
                ("LOST", None),
            ]

            # 同一失败大类按主线登记的真实故障区分，详情和逐次记录必须一致。
            diagnosed = topic("FAILED", "diagnostics")
            for number, diagnostic_code in enumerate(("MODEL_SCHEMA", "MODEL_JSON"), 1):
                record = TaskAttempt(
                    task_id=diagnosed.id,
                    attempt_no=number,
                    fence=number,
                    state="FAILED",
                    error={"code": "ANALYSIS_FAILED", "reason": diagnostic_code + ":不公开"},
                    ended_at=now,
                )
                db.add(record)
                await db.flush()
                assert _attempt_dto(record).error_code == diagnostic_code
            diagnostics = (await read_task_contexts(db, [diagnosed], detail=True))[
                diagnosed.id
            ].issue_history
            assert diagnostics
            assert not diagnostics.retry_succeeded
            assert diagnostics.groups
            assert [g.code for g in diagnostics.groups] == ["MODEL_JSON", "MODEL_SCHEMA"]
            assert all(g.label for g in diagnostics.groups)
            assert "不公开" not in diagnostics.model_dump_json()

            # 显式分章补救不属于该工作流，同工作流仍须核验后续正式发布。
            # 多个历史失败共享同一发布，缺显式来源的 NULL 不能被过滤掉。
            siblings = [add({}, state="FAILED", summary_stage="chapters") for _ in range(4)]
            for sibling in siblings:
                sibling.created_at = failed.created_at
                sibling.workflow_run_id = flow.id
            only_cross = add({}, state="FAILED", digest="cross")
            only_cross.workflow_run_id = flow.id
            add({"source_task_id": str(only_cross.id)}, state="SUCCESS", digest="cross")
            await db.flush()
            same_flow = select(Task.id).where(
                Task.content_id == content, recovered_failure_clause(same_workflow=True)
            )
            assert set(await db.scalars(same_flow)) == {failed.id, *(s.id for s in siblings)}
            assert await read_delivery(db, [only_cross, *siblings]) == (
                set(),
                {only_cross.id, *(s.id for s in siblings)},
            )

            # ADR-334。即便本地接续任务成功且带有明确来源，跳过一组并未交付报告。
            missing = add({}, state="FAILED", digest="missing-detail", summary_stage="detail")
            add(
                {"source_task_id": str(missing.id), "next_request": "detail:2", "run_ids": []},
                state="SUCCESS",
                digest="missing-detail",
                summary_stage="detail",
                recovered_from_task_id=str(missing.id),
                continue_detail=True,
            )
            await db.flush()
            assert await read_detail_delivery(db, missing) == (set(), set(), None)

            prior_page = add({}, state="FAILED", digest="legacy-page", page=0)
            prior_page.created_at = failed.created_at
            await db.flush()
            assert await read_delivery(db, [prior_page]) == (set(), set())
            db.add(
                AuditLog(
                    actor="operator",
                    operation="summary.verified_legacy_page",
                    object_id=prior_page.id,
                    changes={
                        "revision": prior_page.revision,
                        "publisher": str(publisher.id),
                        "version": str(version_id),
                    },
                )
            )
            await db.flush()
            assert await read_delivery(db, [prior_page]) == (set(), set())
            doc.current_version_id = version_id
            await db.flush()
            assert await read_delivery(db, [prior_page]) == (set(), {prior_page.id})
            doc.current_version_id = newer
            await db.flush()
            assert await read_delivery(db, [prior_page]) == (set(), set())
            from finintel.live_media_cleanup import missing_asr_protection
            from finintel.notice_pipeline import _closeout
            from finintel.runtime.exception_receipts import OPERATION, archive_marker
            from finintel.runtime.exception_review import read_reviews

            item = add({}, state="FAILED", digest="older-window", page=2)
            item.created_at = failed.created_at
            await db.flush()
            result = (await read_reviews(db, [item], set(), set()))[item.id]
            assert result.tag
            assert result.status == "REPROCESS"
            assert not (await read_reviews(db, [item], {item.id}, set()))[item.id].tag
            assert not (await read_reviews(db, [item], set(), {item.id}))[item.id].tag
            assert not await _closeout(db, now)
            assert any(
                s.key == f"pipeline.closeout.{session}.live.summary"
                for s in await _closeout(db, now + timedelta(minutes=5))
            )
            from fastapi import HTTPException

            from finintel.runtime.exception_review import change_review

            await change_review(db, item.id, True, result.tag)
            await db.flush()
            reviewed = (await read_reviews(db, [item], set(), set()))[item.id]
            assert reviewed.archived
            assert reviewed.tag
            assert reviewed.tag != result.tag
            assert await db.scalar(select(Task.id).where(Task.id == item.id, archive_marker()))
            with pytest.raises(HTTPException) as exc:
                await change_review(db, item.id, False, result.tag)
            assert exc.value.status_code == 412
            await change_review(db, item.id, False, reviewed.tag)
            await db.flush()
            assert not await db.scalar(select(Task.id).where(Task.id == item.id, archive_marker()))
            assert item.state == "FAILED"

            from finintel.db.models import Setting
            from finintel.recording.retirement import LIVE_DELETE_PREFIX

            rebuild = add({}, kind="prompt.test.rebuild", state="FAILED")
            rebuild.control_reason = "PROMPT_REVIEW_SOURCE_UNAVAILABLE"
            await db.flush()
            assert not await read_reviews(db, [rebuild], set(), set())
            with pytest.raises(HTTPException) as denied:
                await change_review(db, rebuild.id, True, "stale")
            assert denied.value.status_code == 409
            hidden = Setting(key="history.deleted.task." + str(first_success.id), value={})
            db.add(hidden)
            await db.flush()
            assert await read_detail_delivery(db, old) == (set(), {old.id}, None)
            await db.delete(hidden)
            marker = Setting(key=LIVE_DELETE_PREFIX + str(session), value={"revision": 1})
            db.add(marker)
            await db.flush()
            assert await read_detail_delivery(db, old) == (set(), {old.id}, None)
            tag = (await read_reviews(db, [rebuild], set(), set()))[rebuild.id].tag
            assert tag
            rebuild.result_manifest = {"manual_reconciliation_required": True}
            await db.flush()
            with pytest.raises(HTTPException) as pending_review:
                await change_review(db, rebuild.id, True, tag)
            assert pending_review.value.status_code == 409
            rebuild.result_manifest = {}
            await db.flush()
            tag = (await read_reviews(db, [rebuild], set(), set()))[rebuild.id].tag
            assert tag
            await change_review(db, rebuild.id, True, tag)
            await db.flush()
            assert await db.scalar(select(Task.id).where(Task.id == rebuild.id, archive_marker()))
            await db.delete(marker)
            await db.flush()
            undo = (await read_reviews(db, [rebuild], set(), set()))[rebuild.id]
            assert undo.archived
            assert undo.tag
            await change_review(db, rebuild.id, False, undo.tag)
            await db.flush()
            assert not await db.scalar(
                select(Task.id).where(Task.id == rebuild.id, archive_marker())
            )
            assert not await read_reviews(db, [rebuild], set(), set())

            db.add(
                AuditLog(
                    actor="operator",
                    operation=OPERATION,
                    object_id=item.id,
                    changes={
                        "finding": "BACKFILLED",
                        "revision": item.revision,
                        "publisher": str(publisher.id),
                        "publisher_revision": publisher.revision,
                        "version": str(version_id),
                    },
                )
            )
            doc.current_version_id = version_id
            await db.flush()
            assert await read_delivery(db, [item]) == (set(), {item.id})
            with pytest.raises(HTTPException) as exc:
                await change_review(db, item.id, True, reviewed.tag)
            assert exc.value.status_code == 409
            doc.current_version_id = newer
            await db.flush()
            assert await read_delivery(db, [item]) == (set(), set())
            live = await db.get(LiveSession, session)
            assert live
            artifact = uuid4()
            audio = add(
                {}, kind="live_segment.asr", state="FAILED", artifact_id=str(artifact), code="ASR"
            )
            await db.flush()
            assert await missing_asr_protection(db, live, [artifact])
            assert not await missing_asr_protection(db, live, [uuid4()])
            db.add(
                AuditLog(
                    actor="local",
                    operation="live.failed_asr_abandoned",
                    object_id=session,
                    changes={"task_ids": [str(audio.id)], "reason": "delete_confirmed"},
                )
            )
            await db.flush()
            assert not await missing_asr_protection(db, live, [artifact])
            # 已冻结版本不可更新。每项损坏都建一份独立历史版本，对照正式读取入口。
            legacy = {**coverage}
            legacy.pop("no_speech_ms")
            empty_line = [{**lines[0], "text": "\t "}, lines[1]]
            incomplete = {**lines[0]}
            incomplete.pop("raw_version_id")
            placeholder = {**block, "text": " 此段含未匹配的数字，请查看下方引用。 "}
            inverted = [{"start_ms": 100, "end_ms": 10, "reason": "倒置", "precision": "segment"}]
            invalid_line = [{**lines[0], "end_ms": 0}, lines[1]]
            damaged = [
                (coverage, {**view, "version": "  "}),
                ({**coverage, "duration_ms": 0}, view),
                ({**coverage, "transcribed_ms": 50}, view),
                ({**coverage, "gaps": inverted}, {**view, "gaps": inverted}),
                ({**coverage, "lines": invalid_line}, {**view, "citations": invalid_line}),
                *(
                    ({**coverage, "transcribed_bps": rate}, {**view, "transcribed_bps": rate})
                    for rate in (-1, "9000", True, 10001, 8000)
                ),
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
            tail = [{"start_ms": 200, "end_ms": None, "reason": "待核实", "precision": "segment"}]
            open_tail = {**legacy, "duration_ms": None, "transcribed_bps": None, "gaps": tail}
            open_view = {**view, "transcribed_bps": None, "gaps": tail}
            valid = [(legacy, view), (open_tail, open_view)]
            for revision, (snapshot, reading) in enumerate([*valid, *damaged], 3):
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
                if snapshot is legacy or snapshot is open_tail:
                    assert published_summary(frozen).task_id == owner.id
                else:
                    with pytest.raises(
                        ValueError,
                        match=r"正文|引用|冻结逐字稿|缺口|覆盖率|Coverage|LiveTranscriptSummary",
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
            assert await read_delivery(db, historical) == (
                {item.id for item in historical[:2]},
                set(),
            )
            # 同页不同小节可以引用同一原文。两页同时占用该原文，即使合集完整也不能判齐。
            within_page = chapters(1, refs[1])
            overlap = chapters(1, refs[0])
            await db.flush()
            assert await read_delivery(db, [within_page, overlap]) == ({within_page.id}, set())
            doc.current_version_id = version_id
            await _check_receipts(db, content, review, publisher, version_id)
            await _check_expanded_topics(db, content, topic, flow)
            await db.rollback()
    finally:
        await database.dispose()


async def _check_receipts(
    db: AsyncSession, content: UUID, review: dict[str, Any], publisher: Task, version_id: UUID
) -> None:
    now = datetime.now(UTC)
    periods = [
        BudgetPeriod(
            kind=kind,
            period_start=now,
            period_end=now + timedelta(days=1),
            currency="CNY",
            limit_amount=Decimal("1"),
        )
        for kind in ("day", "month")
    ]
    doc = Document(content_id=content, kind="raw_asr")
    db.add_all([doc, *periods])
    await db.flush()

    async def charge(
        task: Task,
        run: AgentRun,
        amount: Decimal,
        usage: dict[str, Any],
        request: str | None = None,
    ) -> UsageLedger:
        db.add(task)
        await db.flush()
        attempt = TaskAttempt(
            task_id=task.id,
            attempt_no=1,
            fence=1,
            state="FAILED" if task.state == "FAILED" else "SUCCEEDED",
            ended_at=now,
        )
        db.add(attempt)
        await db.flush()
        run.task_attempt_id = attempt.id
        db.add(run)
        await db.flush()
        reservation = UsageReservation(
            agent_run_id=run.id,
            request_key=str(uuid4()),
            day_budget_id=periods[0].id,
            month_budget_id=periods[1].id,
            estimated_amount=amount,
            state="settled",
        )
        db.add(reservation)
        await db.flush()
        ledger = UsageLedger(
            reservation_id=reservation.id,
            entry_key=str(uuid4()),
            provider="fixture",
            provider_request_id=request,
            native_amount=amount,
            native_currency="CNY",
            budget_amount=amount,
            budget_currency="CNY",
            fx_rate=Decimal("1"),
            pricing_snapshot={},
            quality="reconciled" if "basis" in usage else "reported",
            usage={"simulated": False, "real_supplier_spend": True, **usage},
        )
        db.add(ledger)
        await db.flush()
        return ledger

    def record(kind: str, result: dict[str, Any]) -> Task:
        return Task(
            kind=kind,
            content_id=content,
            state="PARTIAL_SUCCESS",
            idempotency_key=str(uuid4()),
            result_manifest=result,
        )

    from fastapi import HTTPException

    from finintel.runtime.exception_receipts import OPERATION
    from finintel.runtime.exception_review import change_review, read_reviews
    from finintel.runtime.task_reconciliation import classifications

    async def category(owner: Task) -> str | None:
        await db.flush()
        return await db.scalar(
            select(classifications.c.kind).where(classifications.c.task_id == owner.id)
        )

    from finintel.runtime.exception_receipts import archive_marker

    for side in ("not_sent", "confirmed"):
        reason = (
            "PROMPT_REVIEW_INCOMPLETE"
            if side == "confirmed"
            else "PROMPT_REVIEW_SOURCE_UNAVAILABLE"
        )
        failed = record(
            "prompt.test.summary", {"failure": {"code": reason, "side_effect_state": side}}
        )
        failed.state, failed.control_reason = "FAILED", reason
        db.add(failed)
        await db.flush()
        if side == "confirmed":
            assert not await read_reviews(db, [failed], set(), set())
            run = AgentRun(
                agent_kind="PT-010",
                model_snapshot={},
                input_manifest={},
                state="FAILED",
                finished_at=now,
            )
            await charge(failed, run, Decimal("0.01"), {})
        entry = (await read_reviews(db, [failed], set(), set()))[failed.id]
        assert entry.tag
        assert not entry.archived
        assert not (await read_reviews(db, [failed], {failed.id}, set()))[failed.id].tag
        await change_review(db, failed.id, True, entry.tag)
        await db.flush()
        archived = (await read_reviews(db, [failed], set(), set()))[failed.id]
        assert archived.archived
        assert archived.tag
        assert archived.tag != entry.tag
        assert await db.scalar(select(Task.id).where(Task.id == failed.id, archive_marker()))
        with pytest.raises(HTTPException) as stale:
            await change_review(db, failed.id, False, entry.tag)
        assert stale.value.status_code == 412
        await change_review(db, failed.id, False, archived.tag)
        await db.flush()
        assert failed.state == "FAILED"
        assert not await db.scalar(select(Task.id).where(Task.id == failed.id, archive_marker()))
        if side == "confirmed":
            estimated = record("prompt.test.summary", deepcopy(failed.result_manifest))
            estimated.state, estimated.control_reason = "FAILED", reason
            attempt_run = AgentRun(
                agent_kind="PT-010",
                model_snapshot={},
                input_manifest={},
                state="FAILED",
                finished_at=now,
            )
            await charge(estimated, attempt_run, Decimal("0.01"), {"basis": "reserved_upper_bound"})
            assert not await read_reviews(db, [estimated], set(), set())
        failed.result_manifest = {"failure": {"code": reason, "side_effect_state": "unknown"}}
        await db.flush()
        with pytest.raises(HTTPException) as denied:
            await change_review(db, failed.id, True, entry.tag)
        assert denied.value.status_code == 409

    source = {"failure": {"side_effect_state": "unknown"}}
    old = record("live.summary", source)
    old.state = "FAILED"
    old.created_at = publisher.created_at - timedelta(hours=1)
    unknown = AgentRun(
        agent_kind="PT-010", model_snapshot={}, input_manifest={}, state="UNKNOWN_EXTERNAL"
    )
    await charge(old, unknown, Decimal("0.02"), {"basis": "reserved_upper_bound"})
    assert await category(old) == "DELIVERY"
    from finintel.runtime.exception_review import change_closure
    from finintel.runtime.service import task_search_filter

    async def check_closed(closed: bool) -> str:
        ctx = (await read_task_contexts(db, [old]))[old.id]
        assert ctx.reconciliation_kind == ("CLOSED" if closed else "DELIVERY")
        assert ctx.closure_tag
        assert not ctx.review_tag
        assert not ctx.archived
        _, total, counts = await scope_counts(
            db,
            select(Task).where(Task.id == old.id),
            TaskFilters(include_summary=True, focus="attention"),
        )
        assert counts
        assert counts.manually_closed == int(closed)
        assert counts.delivery_pending == counts.reconciling == total == int(not closed)
        assert old.state == "FAILED"
        assert unknown.state == "UNKNOWN_EXTERNAL"
        for label in ("已人工结案", "待对账", "待核总数", "交付待核"):
            clause = task_search_filter(label)
            assert clause is not None
            actual = await db.scalar(select(Task.id).where(Task.id == old.id, clause))
            assert (actual is not None) == (closed if label == "已人工结案" else not closed)
        return ctx.closure_tag

    with pytest.raises(HTTPException) as unfinished:
        await change_closure(db, old.id, True, "new")
    assert unfinished.value.status_code == 409
    unknown.finished_at = now
    await db.flush()
    first = await check_closed(False)
    with pytest.raises(HTTPException) as ordinary:
        await change_review(db, old.id, True, first)
    assert ordinary.value.status_code == 409
    await change_closure(db, old.id, True, first)
    second = await check_closed(True)
    with pytest.raises(HTTPException) as stale:
        await change_closure(db, old.id, False, first)
    assert stale.value.status_code == 412
    await change_closure(db, old.id, False, second)
    third = await check_closed(False)
    assert third != first
    await change_closure(db, old.id, True, third)
    await check_closed(True)

    prompt = record("prompt.test.reading", source)
    prompt.state = "FAILED"
    other = AgentRun(
        agent_kind="PT-026",
        model_snapshot={},
        input_manifest={},
        state="UNKNOWN_EXTERNAL",
        finished_at=now,
    )
    await charge(prompt, other, Decimal("0.01"), {"basis": "reserved_upper_bound"})
    tag = (await read_task_contexts(db, [prompt]))[prompt.id].closure_tag
    assert tag
    await change_closure(db, prompt.id, True, tag)
    assert await category(prompt) == "CLOSED"
    db.add(
        UsageReservation(
            agent_run_id=other.id,
            request_key=str(uuid4()),
            day_budget_id=periods[0].id,
            month_budget_id=periods[1].id,
            estimated_amount=Decimal("0.01"),
            state="submitted",
        )
    )
    assert await category(prompt) == "BILLING"
    assert not (await read_task_contexts(db, [prompt]))[prompt.id].closure_tag
    with pytest.raises(HTTPException) as pending:
        await change_closure(db, prompt.id, True, tag)
    assert pending.value.status_code == 409
    _, total, counts = await scope_counts(
        db,
        select(Task).where(Task.id == prompt.id),
        TaskFilters(include_summary=True, focus="attention"),
    )
    assert counts
    assert counts.billing_pending == total == 1
    assert not counts.manually_closed
    db.add(
        AuditLog(
            actor="operator",
            operation=OPERATION,
            object_id=old.id,
            changes={
                "finding": "DELIVERED_PENDING",
                "revision": old.revision,
                "publisher": str(publisher.id),
                "publisher_revision": publisher.revision,
                "version": str(version_id),
            },
        )
    )
    assert await category(old) == "DELIVERED"
    _, total, counts = await scope_counts(
        db,
        select(Task).where(Task.id == old.id),
        TaskFilters(include_summary=True, focus="attention"),
    )
    assert counts
    assert not total
    assert counts.delivered_pending == counts.reconciling == 1
    with pytest.raises(HTTPException) as denied:
        await change_review(db, old.id, True, "new")
    assert denied.value.status_code == 409
    db.add(
        UsageReservation(
            agent_run_id=unknown.id,
            request_key=str(uuid4()),
            day_budget_id=periods[0].id,
            month_budget_id=periods[1].id,
            estimated_amount=Decimal("0.01"),
            state="submitted",
        )
    )
    assert await category(old) == "BILLING"

    page = record("live.summary", source)
    page.state = "FAILED"
    page.control_reason = "PUBLICATION_FAILED"
    page.input_manifest = {"semantic_inputs": {"code": "PT-004"}}
    run4 = AgentRun(agent_kind="PT-004", model_snapshot={}, input_manifest={}, state="VALIDATED")
    bill = await charge(page, run4, Decimal("0.01"), {}, str(uuid4()))
    proof = {
        "finding": "LOCAL_FAILURE",
        "revision": page.revision,
        "basis": "legacy_page_reported",
        "run": str(run4.id),
    }
    db.add(AuditLog(actor="operator", operation=OPERATION, object_id=page.id, changes=proof))
    assert await category(page) == "OTHER"
    assert not await read_reviews(db, [page], set(), set())
    db.add(
        AuditLog(
            actor="operator",
            operation=OPERATION,
            object_id=page.id,
            changes={**proof, "ledger": str(bill.id)},
        )
    )
    assert await category(page) is None
    stamp = (await read_reviews(db, [page], set(), set()))[page.id].tag
    assert stamp
    await change_review(db, page.id, True, stamp)
    await db.flush()
    assert (await read_reviews(db, [page], set(), set()))[page.id].archived
    assert page.state == "FAILED"
    refused = {
        **review["candidate"],
        "agent_run_id": str(uuid4()),
        "output": None,
        "reason": "证据不足，拒绝回答",
    }
    task = record("prompt.test.summary", {"prompt_review": {**review, "candidate": refused}})
    candidate = AgentRun(
        id=UUID(refused["agent_run_id"]),
        agent_kind="PT-010",
        model_snapshot={},
        input_manifest={},
        state="PARTIAL",
    )
    await charge(task, candidate, Decimal("0.0001"), {})
    assert await read_delivery(db, [task]) == ({task.id}, set())

    attempt = {
        "outcome": "empty",
        "duration_seconds": "1",
        "usage": {"audio_seconds": "1", "requests": 1},
        "cost_currency": "CNY",
        "actual_cost": "0.01",
    }
    response = ASRResponse.model_validate(
        {
            "text": "",
            "provider_request_id": "gain",
            "cost_currency": "CNY",
            "actual_cost": "0.02",
            "duration_seconds": "1",
            "usage": {"audio_seconds": "2", "requests": 2},
            "attempts": [
                {
                    **attempt,
                    "role": "initial",
                    "preprocessing": "pcm16-v1",
                    "provider_request_id": "raw",
                },
                {
                    **attempt,
                    "role": "empty_recovery",
                    "preprocessing": "gain-v1",
                    "provider_request_id": "gain",
                },
            ],
        }
    ).model_dump(mode="json")
    assert verified_empty_asr(response, "VALIDATED")
    cases: list[Task] = []
    for revision, (request, amount) in enumerate(
        [("gain", "0.02"), ("other", "0.02"), ("gain", "0.01")], 1
    ):
        vid = uuid4()
        owner = record(
            "live_segment.asr",
            {
                "empty_recovery": "still_empty",
                "raw_version_id": str(vid),
                "result_version_ids": [str(vid)],
            },
        )
        run = AgentRun(agent_kind="asr", model_snapshot={}, input_manifest={}, state="VALIDATED")
        receipt = await charge(owner, run, Decimal(amount), response["usage"], request)
        owner.result_manifest = {**owner.result_manifest, "ledger_id": str(receipt.id)}
        db.add(
            DocumentVersion(
                id=vid,
                document_id=doc.id,
                revision=revision,
                origin="source",
                schema_version="raw_asr.v1",
                input_hash="fixture",
                body="",
                payload=response,
                agent_run_id=run.id,
            )
        )
        cases.append(owner)
    await db.flush()
    assert await read_delivery(db, cases) == ({cases[0].id}, set())


async def _check_expanded_topics(
    db: AsyncSession, content: UUID, topic: Callable[..., Task], flow: WorkflowRun
) -> None:
    timeline = Document(content_id=content, kind="timeline")
    raw = Document(content_id=content, kind="raw_asr")
    db.add_all([timeline, raw])
    await db.flush()
    sources = [
        DocumentVersion(
            id=uuid4(),
            document_id=raw.id,
            revision=i + 1,
            origin="source",
            schema_version="raw",
            input_hash=str(uuid4()),
        )
        for i in range(3)
    ]
    db.add_all(sources)
    await db.flush()
    anchors = [
        SourceAnchor(id=uuid4(), source_version_id=v.id, precision="SEGMENT", quote_text="原文")
        for v in sources
    ]
    db.add_all(anchors)
    await db.flush()
    hashes = [c * 64 for c in "abc"]
    prompts = [str(uuid4()) for _ in range(3)]
    ids = [str(v.id) for v in sources]

    async def run(state: str, **changes: Any) -> tuple[Task, AgentRun]:
        success = state == "SUCCESS"
        size = 3 if success else 2
        task = topic(state, str(uuid4()))
        task.control_reason = None if success else "ANALYSIS_FAILED"
        task.workflow_run_id = flow.id
        await db.flush()
        attempt = TaskAttempt(
            task_id=task.id,
            attempt_no=1,
            fence=1,
            state="SUCCEEDED" if success else "FAILED",
            ended_at=datetime.now(UTC),
        )
        db.add(attempt)
        await db.flush()
        agent = AgentRun(
            task_attempt_id=attempt.id,
            agent_kind="PT-003",
            model_snapshot={},
            state="VALIDATED" if success else "FAILED",
            input_manifest={
                "base_version_ref": None,
                "anchors": {"count": size, "hashes": hashes[:size]},
                "prompt_version_ids": prompts,
                "input_version_ids": ids[:size],
                **changes,
            },
        )
        db.add(agent)
        await db.flush()
        return task, agent

    valid, _ = await run("FAILED")
    other_flow, _ = await run("FAILED")
    other_flow.workflow_run_id = None
    invalid = []
    damages: list[dict[str, Any]] = [
        {"anchors": {"count": 2, "hashes": list(reversed(hashes[:2]))}},
        {"anchors": {"count": 2, "hashes": [hashes[0], hashes[2]]}},
        {"anchors": {"count": 2, "hashes": "bad"}},
        {"anchors": {"count": 1, "hashes": hashes[:2]}},
        {"anchors": {"count": 0, "hashes": []}},
        {"input_version_ids": [ids[0], str(uuid4())]},
        {"prompt_version_ids": list(reversed(prompts))},
        {"base_version_ref": str(uuid4())},
    ]
    for damage in damages:
        invalid.append((await run("FAILED", **damage))[0])
    held, _ = await run("FAILED")
    held.result_manifest = {"manual_reconciliation_required": True}
    invalid.append(held)
    for field in ("base", "session_id"):
        wrong, _ = await run("FAILED")
        wrong.input_manifest = {
            **wrong.input_manifest,
            "semantic_inputs": {**wrong.input_manifest["semantic_inputs"], field: str(uuid4())},
        }
        invalid.append(wrong)
    replaced = topic("CANCELLED", "old-window")
    replaced.control_reason = "input_superseded"
    replaced.result_manifest = {"superseded": True}
    done, agent = await run("SUCCESS")
    checks = [valid, other_flow, *invalid]
    assert await read_delivery(db, checks) == (set(), set())
    version = DocumentVersion(
        id=uuid4(),
        document_id=timeline.id,
        revision=1,
        origin="ai",
        agent_run_id=agent.id,
        schema_version="timeline-live-v1",
        input_hash=str(uuid4()),
        payload={"simulated": False},
    )
    done.result_manifest = {"result_version_ids": [str(version.id)]}
    db.add(version)
    await db.flush()
    timeline.current_version_id = version.id
    db.add_all(
        [
            VersionInput(version_id=version.id, input_version_id=s.id, role="raw_asr")
            for s in sources
        ]
    )
    for i, anchor in enumerate(anchors):
        assert await read_delivery(db, checks) == (set(), set())
        db.add(VersionCitation(version_id=version.id, anchor_id=anchor.id, position=i))
        await db.flush()
    done.result_manifest = {**done.result_manifest, "manual_reconciliation_required": True}
    await db.flush()
    assert await read_delivery(db, checks) == (set(), set())
    done.result_manifest = {"result_version_ids": [str(version.id)]}
    await db.flush()
    fixed = {valid.id, other_flow.id}
    assert await read_delivery(db, checks) == (set(), fixed)
    assert await read_detail_delivery(db, valid) == (set(), {valid.id}, done.id)
    scoped = select(Task.id).where(Task.id.in_([t.id for t in checks]))
    assert set(await db.scalars(scoped.where(recovered_failure_clause(same_workflow=True)))) == {
        valid.id
    }
    for name, expected in [
        ("直播已恢复", fixed),
        ("直播未恢复失败", {t.id for t in invalid if t != held}),
        ("直播待对账", {held.id}),
    ]:
        clause = live_metric_clause(name)
        assert clause is not None
        assert set(await db.scalars(scoped.where(clause))) == expected
    row = next(r for r in await stage_health(db, content) if r.kind == "live.topics")
    assert row.failures - row.unrecovered_failures == 4  # 另有同一窗口与显式摘录各一项
    assert row.reconciling == 1
    assert valid.state == "FAILED"
    assert not db.dirty
    from finintel.runtime.task_replacements import read_replacements

    assert await read_replacements(db, [replaced]) == {replaced.id: done.id}
    done.result_manifest = {**done.result_manifest, "manual_reconciliation_required": True}
    await db.flush()
    assert await read_replacements(db, [replaced]) == {}
    done.result_manifest = {"result_version_ids": [str(version.id)]}
    replaced.control_reason = "cancel_requested"
    await db.flush()
    assert await read_replacements(db, [replaced]) == {}


def test_historical_run_receipt_pg() -> None:
    asyncio.run(_historical_run_receipt())


async def _historical_run_receipt() -> None:
    from finintel.runtime.terminal_runs import close_runs

    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    run_id = uuid4()
    when = datetime.now(UTC) - timedelta(hours=1)
    try:
        async with database.session() as db, db.begin():
            task = Task(
                kind="runtime.fake",
                state="FAILED",
                control_reason="INVALID_ANALYSIS",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={},
            )
            db.add(task)
            await db.flush()
            attempt = TaskAttempt(
                task_id=task.id, attempt_no=1, fence=1, state="FAILED", ended_at=when
            )
            db.add(attempt)
            await db.flush()
            db.add(
                AgentRun(
                    id=run_id,
                    task_attempt_id=attempt.id,
                    agent_kind="PT-004",
                    state="RUNNING",
                    created_at=when - timedelta(seconds=2),
                    input_manifest={},
                    model_snapshot={},
                )
            )
        async with database.session() as db:
            plan = await close_runs(db)
            assert plan["count"] == 1
        async with database.session() as db:
            with pytest.raises(ValueError, match="核验计划"):
                await close_runs(db, "wrong")
        async with database.session() as db, db.begin():
            assert (await close_runs(db, plan["digest"]))["applied"]
        async with database.session() as db:
            assert (await close_runs(db))["count"] == 0
            assert await db.scalar(select(AgentRun.state).where(AgentRun.id == run_id)) == "FAILED"
            assert await db.scalar(select(AuditLog.id).where(AuditLog.object_id == run_id))
    finally:
        await database.dispose()
