"""显式 HTTP 替身验证单场任务、费用、发布与读取，不接触平台或供应商。"""

import asyncio
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetReservation, BudgetWaiting
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import ReleaseWrite, check_release_evidence
from finintel.ai.prompt_review import REAL_KINDS, ReviewWrite, build_spec
from finintel.ai.service_runtime import (
    RuntimeServiceValues,
    SharedCredentialVersion,
    StoredRuntimeVersion,
)
from finintel.config.models import AnalysisPilot, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    LiveSession,
    PlatformAccount,
    PromptTemplate,
    SearchChunk,
    Setting,
    Task,
    TaskAttempt,
    VersionCitation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import mount_documents
from finintel.live_policy import CREATOR_PREFIX
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskDraft
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.final_coalesce import final_timeline_entries
from finintel.timeline.final_store import current
from finintel.timeline.hierarchy import next_node, node_count
from finintel.timeline.live_window import next_window
from finintel.timeline.transcript_final import freeze_report, windows

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_analysis_pipeline() -> None:
    from test_local_transcript import _run

    asyncio.run(_run(((0, 35000, "原始语句"), (35000, 41000, "第二句")), [], None, automatic=True))


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
@pytest.mark.parametrize("failure", ["ANALYSIS_FAILED", "PUBLICATION_FAILED"])
def test_manual_report(failure: str) -> None:
    from test_local_transcript import _run

    asyncio.run(
        _run(
            ((0, 35000, "第一句"), (35000, 41000, "第二句")),
            [],
            None,
            automatic=True,
            manual=failure,
        )
    )


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_long_summary_without_topics() -> None:
    from test_local_transcript import _run

    segments = tuple((i * 1000, i * 1000 + 1000, f"第{i}段") for i in range(513))
    asyncio.run(_run(segments, [], None, automatic=True))


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_unknown_analysis_stops_resend() -> None:
    from test_coverage_db import seed_ended

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            session = await seed_ended(database)
            await automatic_report(database, session, [{}], {}, unknown=True)
        finally:
            await database.dispose()

    asyncio.run(scenario())


async def automatic_report(
    database: Database,
    session: UUID,
    finals: list[dict[str, Any]],
    report: dict[str, Any],
    *,
    unknown: bool = False,
    manual: str = "",
    truncate: bool = False,
    repeat_cut: bool = False,
) -> None:
    calls = []
    cut = False
    reject_once = len(finals) == 1 and not manual
    reply: dict[str, Any] = {}
    produced: list[dict[str, Any]] = []

    def chat(req: httpx.Request) -> httpx.Response:
        nonlocal reject_once
        assert req.url.path.endswith("chat/completions")
        if unknown:
            calls.append("unknown")
            return httpx.Response(503)
        if reject_once:
            reject_once = False
            return httpx.Response(429)
        calls.append(json.loads(req.content)["model"])
        return httpx.Response(
            200,
            json={
                "id": f"analysis-{session}-{len(calls)}",
                "model": calls[-1],
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"decision": "final", "output": reply}, ensure_ascii=False
                            )
                        },
                        "finish_reason": "length" if cut else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    recurring = bool(manual) or len(finals) > 1
    topics = len(finals) <= 8
    if recurring:
        async with database.session_factory.begin() as db:
            fixture = await db.get(LiveSession, session)
            assert fixture
            if manual:
                fixture.state = "CLOSED"
            # 升级前已开启总结的关场样本，应可延续原有处理，保留下播尾窗时间。
            db.add(
                Setting(
                    key=CREATOR_PREFIX + str(fixture.creator_id),
                    value={
                        "settings": {"summary": True, "timeline": bool(manual)},
                        "since": {
                            "summary": fixture.created_at.isoformat(),
                            "timeline": fixture.created_at.isoformat(),
                        },
                    },
                )
            )
    pilot = AnalysisPilot(
        session_id="account" if recurring else session, limit_cny=Decimal("5"), max_calls=100
    )
    pricing = CorrectionPilot(
        session_id="account" if recurring else session,
        limit_cny=Decimal("1"),
        max_calls=2,
        price_version="correction-fixture",
        input_per_million=Decimal("2"),
        output_per_million=Decimal("8"),
    )
    provider = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pricing, transport=httpx.MockTransport(chat)
    )
    pro = DeepSeekCorrectionProvider(
        SecretStr("fixture"),
        pricing,
        model_id="deepseek-v4-pro",
        transport=httpx.MockTransport(chat),
    )
    now = datetime.now(UTC)
    config = StoredRuntimeVersion(
        key="deepseek.pro",
        revision=1,
        published_at=now,
        values=RuntimeServiceValues(
            endpoint="https://api.deepseek.com/chat/completions",
            model_id="deepseek-v4-pro",
            price_version="correction-fixture",
            input_per_million=Decimal("2"),
            output_per_million=Decimal("8"),
        ),
    )
    shared = SharedCredentialVersion(
        revision=1, published_at=now, credential_ref=uuid4(), envelope="fixture"
    )
    reading = (
        DeepSeekCorrectionProvider(
            SecretStr("fixture"),
            ReadingLayoutPilot.model_validate(pricing.model_dump(exclude={"auto_apply"})),
            transport=httpx.MockTransport(chat),
        )
        if recurring
        else None
    )
    audio = DeepSeekASRProvider(
        ROOT,
        SecretStr("fixture"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(lambda _: httpx.Response(400)),
    )
    try:
        worker, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=audio,
            real_sessions=() if recurring else (session,),
            account_mode=recurring,
            real_reading=reading,
            real_correction=provider,
            analysis_pilot=pilot,
            real_pro=pro,
            runtime_configs={"deepseek.pro": config},
            shared_credential=shared,
        )
        if truncate:
            # 旧版汇编的冻结任务必须仍能续算和只读重投影。
            old = await stack.prompts.published_snapshot("PT-010")
            draft = await stack.prompts.save_draft(
                code="PT-010",
                body="旧版 PT-010 分章汇编回归样本",
                output_schema=old.task.output_schema,
                variables=old.task.variables,
                change_reason="旧协议兼容性回归",
            )
            await stack.prompts.publish(draft.id)
        coverage = (await freeze_report(stack, session)).coverage
        handler = AnalysisHandler(stack, pilot)
        router = APIRouter()
        mount_documents(router, database)
        app = FastAPI()
        app.include_router(router)
        path = f"/contents/{coverage.content_id}/live-summary"

        async def execute(live: bool, partial: bool = False) -> None:
            produced.clear()

            async def queued() -> set[UUID]:
                async with database.session() as db:
                    return set(
                        await db.scalars(
                            select(Task.id).where(
                                Task.content_id == coverage.content_id,
                                Task.state == "QUEUED",
                                Task.kind.in_(("live.analysis", "live.topics", "live.summary")),
                            )
                        )
                    )

            before = await queued()
            task = await handler.scan(worker.runtime, live=live, selected=session)
            assert task
            created_ids = sorted((await queued()) - before)
            assert created_ids
            assert task in created_ids
            async with database.session() as db:
                rows = (
                    await db.execute(
                        select(Task.id, Task.input_manifest).where(Task.id.in_(created_ids))
                    )
                ).all()
            created = sorted(
                ((task_id, manifest) for task_id, manifest in rows),
                key=lambda row: int((row[1].get("semantic_inputs") or {}).get("page") or 0),
            )
            repeated = await AnalysisHandler(stack, pilot).scan(
                worker.runtime, live=live, selected=session
            )
            if len(created) == 1:
                assert repeated == task
            else:
                # 独立分章一次扫描最多登记两条任务；占满两个并发槽后重复扫描不新增。
                assert len(created) == 2
                assert repeated is None
            original_reply = dict(reply)
            try:
                for task_id, manifest in created:
                    inputs = manifest.get("semantic_inputs") or {}
                    if len(created) > 1 and inputs.get("code") == "PT-010":
                        lines = windows(coverage)[int(inputs["page"])]
                        refs = [str(line.anchor_id) for line in lines]
                        reply.clear()
                        reply.update(
                            {
                                **report,
                                "brief": lines[0].text[:120],
                                "brief_anchor_refs": refs[:1],
                                "sections": [
                                    {
                                        "heading": "回查",
                                        "text": lines[0].text[:120],
                                        "kind": "creator_statement",
                                        "anchor_refs": refs,
                                        "evidence_refs": [],
                                    }
                                ],
                            }
                        )
                    status = await worker.task_worker.execute(
                        task_id=task_id, dispatch_generation=1, worker_id="offline-analysis"
                    )
                    if status == "failed:ANALYSIS_FAILED" and not recurring and not calls:
                        retry = await worker.runtime.retry_now(task_id)
                        assert retry.task.dispatch_generation == 2
                        status = await worker.task_worker.execute(
                            task_id=task_id, dispatch_generation=2, worker_id="offline-recovery"
                        )
                    if cut:
                        assert status == "failed:SUMMARY_TRUNCATED"
                        continue
                    assert status == (
                        "completed:PARTIAL_SUCCESS" if partial else "completed:SUCCESS"
                    ), (
                        status,
                        len(calls),
                        (await worker.runtime.get_task(task_id)).task.result_manifest.keys(),
                    )
                    produced.append(dict(reply))
            finally:
                if len(created) > 1:
                    reply.clear()
                    reply.update(original_reply)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get(path)).status_code == 204
            if unknown:
                task = await handler.scan(worker.runtime, live=True)
                assert task
                assert (
                    await worker.task_worker.execute(
                        task_id=task, dispatch_generation=1, worker_id="fault"
                    )
                    == "failed:ANALYSIS_FAILED"
                )
                async with database.session() as db:
                    assert await worker.runtime.reconciliation_required(
                        db, (await worker.runtime.get_task(task)).task
                    )
                excerpt = await handler.scan(worker.runtime, live=True)
                assert excerpt
                excerpt_task = (await worker.runtime.get_task(excerpt)).task
                if excerpt == task:
                    raise AssertionError(excerpt_task.input_manifest)
                excerpt_status = await worker.task_worker.execute(
                    task_id=excerpt, dispatch_generation=1, worker_id="excerpt"
                )
                assert excerpt_status == "completed:SUCCESS", (
                    excerpt_status,
                    excerpt_task.control_reason,
                    excerpt_task.result_manifest,
                )
                follow = await handler.scan(worker.runtime, live=True)
                if follow:
                    follow_inputs = (await worker.runtime.get_task(follow)).task.input_manifest[
                        "semantic_inputs"
                    ]
                    failed_inputs = (await worker.runtime.get_task(task)).task.input_manifest[
                        "semantic_inputs"
                    ]
                    assert follow_inputs.get("digest") != failed_inputs.get("digest")
                assert await handler.scan(worker.runtime, live=False)
                assert calls == ["unknown"]
                return
            by_id = {str(line.anchor_id): line.text for line in coverage.lines}
            count = 0
            delta: dict[str, Any] = {}
            while topics:
                async with database.session() as db:
                    window = await next_window(db, session, simulated=False)
                if not window:
                    break
                assert count < len(by_id)
                reply = {
                    "base_version_ref": str(window.base) if window.base else None,
                    "operations": [
                        {
                            "op": "APPEND",
                            "local_key": f"a{i}",
                            "entry": {
                                "heading": "样本",
                                "summary": by_id[str(key)][:120],
                                "anchor_refs": [str(key)],
                                "state": "closed",
                            },
                        }
                        for i, key in enumerate(window.anchor_ids)
                    ],
                    "continuity_notes": [],
                }
                if truncate and not count:
                    reply["operations"][0]["local_key"] = "duplicate"
                    reply["operations"].append(reply["operations"][0])
                if manual and not count:
                    task = await handler.scan(worker.runtime, live=True, selected=session)
                    assert task
                    from contextlib import nullcontext
                    from unittest.mock import patch

                    if manual == "ANALYSIS_FAILED":
                        reply = {}
                    with (
                        patch(
                            "finintel.timeline.analysis.publish",
                            side_effect=ValueError("模拟写入冲突"),
                        )
                        if manual == "PUBLICATION_FAILED"
                        else nullcontext()
                    ):
                        assert await worker.task_worker.execute(
                            task_id=task, dispatch_generation=1, worker_id="invalid"
                        ) == (
                            "failed:publication_failed"
                            if manual == "PUBLICATION_FAILED"
                            else "failed:ANALYSIS_FAILED"
                        )
                await execute(True)
                delta = reply
                count += 1
            assert bool(count) == topics
            assert (await client.get(path.replace("live-summary", "timeline"))).status_code == (
                200 if topics else 204
            )
            for page in finals:
                reply = page
                await execute(False)
                assert (await client.get(path)).status_code == 204
            # 最终分窗完成后立即发布大主题时间轴，整场总结仍未开始。
            assembled = None
            if topics:
                await execute(False)
                assembled = await client.get(path.replace("live-summary", "timeline"))
                assert assembled.status_code == 200
                expected_entries = final_timeline_entries(coverage, finals)
                assert [
                    (entry["heading"], entry["summary"], entry["anchor_ids"])
                    for entry in assembled.json()["entries"]
                ] == [
                    (entry["heading"], entry["summary"], entry["anchor_refs"])
                    for entry in expected_entries
                ]
                assert (await client.get(path)).status_code == 204
            if truncate:
                cut = True
                await execute(False)
                cut = False
                for index in range(3):
                    cut = repeat_cut and index in (0, 2)
                    recovery = await handler.plan(live=False, selected=session)
                    assert recovery
                    assert recovery.node
                    refs = [str(line.anchor_id) for line in recovery.node.lines]
                    reply = {
                        **report,
                        "brief_anchor_refs": refs,
                        "sections": [{**report["sections"][0], "anchor_refs": refs}],
                    }
                    await execute(False, recovery.node.root and coverage.partial)
                if repeat_cut:
                    cut = False
                    await execute(False, coverage.partial)
                    first = (await client.get(path)).json()
                    assert first["title"] == "整场总结 · 分章汇编"
                    assert first["brief"]["text"] == "本场依次谈到前半段、后半段。"
                    # 仅在临时库模拟上一版的冻结结果，验证幂等升级不重新外呼。
                    from finintel.ai.resources import canonical_sha256
                    from finintel.timeline.transcript_final import ReplayReport

                    async with database.session_factory.begin() as db:
                        doc, previous_head = await current(db, session, coverage.content_id)
                        assert doc
                        assert previous_head
                        raw = {k: previous_head.payload[k] for k in ReplayReport.model_fields}
                        legacy = dict(previous_head.payload)
                        legacy.pop("projection")
                        legacy["view"] = {**legacy["view"], "version": canonical_sha256(raw)}
                        from finintel.db.models import DocumentVersion

                        previous = DocumentVersion(
                            document_id=doc.id,
                            parent_version_id=previous_head.id,
                            revision=previous_head.revision + 1,
                            origin="ai",
                            input_hash=previous_head.input_hash,
                            schema_version=previous_head.schema_version,
                            payload=legacy,
                            body=previous_head.body,
                        )
                        db.add(previous)
                        await db.flush()
                        doc.current_version_id = old_id = previous.id
                    await execute(False, coverage.partial)
                    async with database.session() as db:
                        _, updated = await current(db, session, coverage.content_id)
                        assert updated
                        assert updated.parent_version_id == old_id
                        assert updated.payload["view"] == first
                assert not await handler.scan(worker.runtime, live=False, selected=session)
                assert set(calls) == {"deepseek-flash", "deepseek-v4-pro"}
                assert calls.count("deepseek-flash") == count + len(finals)
                assert calls.count("deepseek-v4-pro") >= 4
                assert (await client.get(path)).status_code == 200
                from finintel.timeline.progress import read_progress

                async with database.session() as db:
                    progress = await read_progress(db, session, coverage.content_id)
                    assert progress.timeline_bps == 10000
                    assert progress.transcript_bps == 10000
                assert assembled is not None
                timeline = (await client.get(path.replace("live-summary", "timeline"))).json()
                assert timeline["version_id"] == assembled.json()["version_id"]
                assert [e["heading"] for e in timeline["entries"]] == [
                    e["heading"] for e in expected_entries
                ]
                return
            saved: list[dict[str, Any]] = []
            while True:
                node = next_node(coverage, tuple(finals), tuple(saved))
                if recurring:
                    refs = [str(line.anchor_id) for line in node.lines]
                    reply = {
                        **report,
                        "brief": node.lines[0].text[:120],
                        "brief_anchor_refs": refs[:1],
                        "sections": [
                            {
                                "heading": "回查",
                                "text": node.lines[0].text[:120],
                                "kind": "creator_statement",
                                "anchor_refs": refs,
                                "evidence_refs": [],
                            }
                        ],
                    }
                else:
                    reply = report
                if node.root:
                    keys = [f"s{i}" for i in range(1, len(node.lines) + 1)]

                    def section(name: str, text: str, refs: list[str] = keys) -> dict[str, Any]:
                        return {
                            "heading": name,
                            "text": text,
                            "anchor_refs": refs,
                            "kind": "creator_statement",
                            "evidence_refs": [],
                        }

                    reply = {
                        **report,
                        "title": "两段谈话的要点",
                        "brief": "谈话内容概括",
                        "brief_anchor_refs": keys[:1],
                        "sections": [
                            section("结论｜主要观点", "概括观点"),
                            section("专题｜谈话", "专题例子"),
                        ],
                    }
                    await execute(False)
                    assert (await client.get(path)).status_code == 204
                    if len(coverage.lines) > 3:
                        reply = {**reply, "sections": [section("要点｜要点说明", "额外提示")]}
                        await execute(False)
                    reply = {**reply, "sections": [section("详述｜谈话｜条件", "条件分析")]}
                    await execute(False, coverage.partial)
                    break
                await execute(False)
                saved.extend(produced)
                assert (await client.get(path)).status_code == 204
            assert not await handler.scan(worker.runtime, live=False, selected=session)
            response = await client.get(path)
            view = response.json()
            assert response.headers["etag"] == f'"{view["version"]}"'
            assert view["title"] == "两段谈话的要点"
            assert view["brief"]["heading"] == "主题摘要"
            assert not view["simulated"]
            assert view["partial"] == coverage.partial
            assert len(view["citations"]) == len(by_id)
            summaries = node_count(len(finals)) + 1 + int(len(coverage.lines) > 3)
            assert len(calls) == count + len(windows(coverage)) + summaries
            assert set(calls[-summaries:]) == {"deepseek-v4-pro"}
            assert set(calls[:-summaries]) == {"deepseek-flash"}
            assert [s["heading"] for s in view["sections"]] == [
                "结论｜主要观点",
                "专题｜谈话",
                *(["要点｜要点说明"] if len(coverage.lines) > 3 else []),
                "详述｜谈话｜条件",
            ]
            if assembled is not None:
                final_timeline = (await client.get(path.replace("live-summary", "timeline"))).json()
                assert final_timeline["version_id"] == assembled.json()["version_id"]
                assert [entry["heading"] for entry in final_timeline["entries"]] == [
                    entry["heading"] for entry in expected_entries
                ]
            async with database.session() as db:
                doc, head = await current(db, session, coverage.content_id)
                assert doc
                assert head
                assert head.agent_run_id
                assert view["task_id"] == head.payload["task_id"]
                publisher = await db.get(Task, UUID(view["task_id"]))
                assert publisher is not None
                assert publisher.kind == "live.summary"
                assert await db.scalar(
                    select(func.count())
                    .select_from(SearchChunk)
                    .where(SearchChunk.version_id == head.id)
                ) == 1 + len(view["sections"])
                assert await db.scalar(
                    select(func.count())
                    .select_from(VersionCitation)
                    .where(VersionCitation.version_id == head.id)
                ) == len(by_id)
            for cap, limit in ((Decimal("5"), len(calls)), (Decimal("0.00000001"), 100)):
                reservation = await stack.budgets.reserve(
                    request_key=str(uuid4()),
                    amount=Decimal("0.001"),
                    agent_run_id=head.agent_run_id,
                    analysis_content_cap=(coverage.content_id, cap, limit),
                )
                if recurring:
                    assert isinstance(reservation, BudgetReservation)
                    await stack.budgets.release_before_send(reservation.id)
                else:
                    assert isinstance(reservation, BudgetWaiting)
                    assert reservation.reason == "analysis_pilot_limit"
            if not recurring:
                async with database.session_factory.begin() as db:
                    ended = await db.get(LiveSession, session)
                    assert ended
                    ended.state = "CLOSED"
                for code, sample in (("PT-003", delta), ("PT-004", finals[-1]), ("PT-010", reply)):
                    reply = sample
                    original = await stack.prompts.published_snapshot(code)
                    async with database.session_factory.begin() as db:
                        source_id = await db.scalar(
                            select(AgentRun.id)
                            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                            .join(Task, Task.id == TaskAttempt.task_id)
                            .where(
                                Task.content_id == coverage.content_id,
                                AgentRun.agent_kind == code,
                                AgentRun.state == "VALIDATED",
                            )
                            .order_by(AgentRun.created_at.desc())
                            .limit(1)
                        )
                        assert source_id
                        candidate = await stack.prompts.create_review_draft(
                            db,
                            code=code,
                            base_version_id=original.task.id,
                            body=original.task.body + "\n保留原文条件。",
                            reason="临时库独立评测",
                        )
                        template = await db.get(PromptTemplate, original.task.template_id)
                        assert template
                        spec = await build_spec(
                            db,
                            stack.resources,
                            template,
                            ReviewWrite(
                                task_code=code,
                                mode="provider",
                                source_run_id=source_id,
                                baseline_version_id=original.task.id,
                                candidate_version_id=candidate.id,
                                max_cost_cny=Decimal("2"),
                                review_model="flash",
                            ),
                        )
                    job = TaskDraft(
                        kind=REAL_KINDS[code],
                        queue="batch_analysis",
                        workflow_key="prompt.review",
                        workflow_version="1",
                        scope_key=str(uuid4()),
                        node_id="compare_versions",
                        semantic_inputs=spec.model_dump(mode="json"),
                        config_signature="prompt-review-v1",
                        handler="prompt.review",
                        content_id=coverage.content_id,
                        external_side_effects=True,
                    )
                    review_task = (await worker.runtime.create_task(job)).task
                    state = await worker.task_worker.execute(
                        task_id=review_task.id, dispatch_generation=1, worker_id="mock-review"
                    )
                    assert state == "completed:SUCCESS", (code, state)
                    async with database.session() as db:
                        await check_release_evidence(
                            db,
                            stack.resources,
                            template,
                            candidate,
                            ReleaseWrite(
                                expected_published_version_id=original.task.id,
                                test_task_ids=(review_task.id,),
                                review_note="离线验证",
                            ),
                        )
                        _, after = await current(db, session, coverage.content_id)
                        assert after
                        assert after.id == head.id
                    assert (
                        await stack.prompts.published_snapshot(code)
                    ).task.id == original.task.id
            if manual:
                from finintel.live_reprocess import LiveReprocessRequest, reprocess

                reply = report
                old_count = len(calls)
                for request in (
                    LiveReprocessRequest(stage="timeline"),
                    LiveReprocessRequest(stage="summary"),
                ):
                    preview = await reprocess(worker.runtime, session, request)
                    receipt = await reprocess(
                        worker.runtime,
                        session,
                        request.model_copy(update={"confirm": preview.digest}),
                    )
                    assert receipt.task_id
                    status = await worker.task_worker.execute(
                        task_id=receipt.task_id, dispatch_generation=1, worker_id="manual"
                    )
                    assert status == (
                        "completed:PARTIAL_SUCCESS"
                        if request.stage == "summary" and coverage.partial
                        else "completed:SUCCESS"
                    ), (status, len(calls))
                    assert len(calls) == old_count + int(request.stage == "summary")
                async with database.session() as db:
                    _, latest = await current(db, session, coverage.content_id)
                    assert latest
                    assert latest.parent_version_id == head.id
            async with database.session_factory.begin() as db:
                live = await db.get(LiveSession, session)
                assert live
                account = await db.get(PlatformAccount, live.account_id)
                assert account
                account.room_id = "456"
            from finintel.timeline.analysis import eligible

            async with database.session() as db:
                assert not await eligible(db, session)
            print("HTTP 替身增量、重建、总结、引用", count, len(finals), summaries, len(by_id))
    finally:
        if reading:
            await reading.close()
        await pro.close()
        await provider.close()
        await audio.close()


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
@pytest.mark.parametrize("repeat_cut", [False, True])
def test_resume_truncated_summary(repeat_cut: bool) -> None:
    from test_coverage_db import seed_ended

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            session = await seed_ended(database, ((0, 35000, "前半段"), (35000, 52000, "后半段")))
            from finintel.timeline.coverage import read_coverage

            async with database.session() as db:
                coverage = await read_coverage(db, session)
            entries = [
                {
                    "heading": line.text,
                    "summary": line.text,
                    "state": "closed",
                    "anchor_refs": [str(line.anchor_id)],
                }
                for line in coverage.lines
            ]
            report = {
                "title": "分章重建",
                "brief": "原话",
                "sections": [
                    {
                        "heading": "原话",
                        "text": "原话",
                        "kind": "creator_statement",
                        "evidence_refs": [],
                    }
                ],
                "limitations": [],
                "brief_evidence_refs": [],
            }
            await automatic_report(
                database,
                session,
                [{"entries": entries, "coverage_notes": []}],
                report,
                truncate=True,
                repeat_cut=repeat_cut,
            )
        finally:
            await database.dispose()

    asyncio.run(scenario())
