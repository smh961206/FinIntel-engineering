"""显式 HTTP 替身验证单场任务、费用、发布与读取，不接触平台或供应商。"""

import asyncio
import json
import os
import signal
import sys
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from live_fixture import chat_tariff, temporary_summary_prompt, temporary_summary_route
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetReservation, BudgetWaiting
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import ReleaseWrite, check_release_evidence
from finintel.ai.prompt_review import REAL_KINDS, ReviewWrite, build_spec
from finintel.ai.scene_routing import default_route
from finintel.ai.service_policy import POLICY_KEY
from finintel.ai.service_runtime import (
    RuntimeServiceValues,
    SharedCredentialVersion,
    StoredRuntimeVersion,
)
from finintel.config.models import AnalysisPilot, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    PlatformAccount,
    PromptTemplate,
    RecordingRun,
    SearchChunk,
    Setting,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import mount_documents
from finintel.live_policy import CREATOR_PREFIX
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import TaskDraft
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.final_coalesce import final_timeline_entries
from finintel.timeline.final_store import current
from finintel.timeline.hierarchy import next_node, node_count
from finintel.timeline.live_window import next_window
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE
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


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
@pytest.mark.parametrize(
    ("gap", "reject_page", "kill_worker", "lost_overview"),
    [
        (False, False, False, False),
        (True, False, False, False),
        (True, True, False, False),
        (True, False, True, False),
        (False, False, False, True),
    ],
)
def test_three_summary_tasks(
    gap: bool, reject_page: bool, kill_worker: bool, lost_overview: bool
) -> None:
    from test_coverage_db import seed_ended

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            session = await seed_ended(
                database, ((0, 1000, "原始语句"), (2000 if gap else 1000, 3000, "第二句"))
            )
            route = default_route("PT-010").model_dump(exclude={"profiles"})
            profiles = {
                key: {
                    **route,
                    "max_tokens": 3100 + i,
                    "timeout_seconds": 120 + i,
                    "model": "pro" if i == 0 else "flash",
                    "thinking": i == 2,
                }
                for i, key in enumerate(("chapter_page", "chapter_merge", "overview", "detail"))
            }
            async with temporary_summary_route(database, 71, {**route, "profiles": profiles}):
                await automatic_report(
                    database,
                    session,
                    [],
                    {},
                    three_tasks=True,
                    two_pages=gap,
                    reject_page=reject_page,
                    kill_worker=kill_worker,
                    lost_overview=lost_overview,
                )
        finally:
            await database.dispose()

    asyncio.run(scenario())


async def crash_worker(session: UUID, task: UUID) -> None:
    from unittest.mock import patch

    from finintel.timeline.summary_tasks import SummaryStage

    async def first_page(stage: SummaryStage, profile: str, nodes: list[Any]) -> None:
        assert profile == "chapter_page"
        await stage.call("chapter_page:0", nodes[0])
        print("checkpoint committed", flush=True)
        await asyncio.Event().wait()

    db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    with patch.object(SummaryStage, "layer", first_page):
        await automatic_report(
            db, session, [], {}, three_tasks=True, two_pages=True, child_task=task
        )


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
    three_tasks: bool = False,
    two_pages: bool = False,
    reject_page: bool = False,
    kill_worker: bool = False,
    lost_overview: bool = False,
    child_task: UUID | None = None,
) -> None:
    calls = []
    cut = False
    reject_once = len(finals) == 1 and not manual
    reply: dict[str, Any] = {}
    produced: list[dict[str, Any]] = []
    attempts: list[str] = []

    revised = False

    def chat(req: httpx.Request) -> httpx.Response:
        nonlocal reject_once
        assert req.url.path.endswith("chat/completions")
        if unknown:
            calls.append("unknown")
            return httpx.Response(503)
        if reject_once:
            reject_once = False
            return httpx.Response(429)
        body = json.loads(req.content)
        calls.append(body["model"])
        answer = reply
        if truncate and len(calls) == 1:
            # 首次返回重复操作，第二次由真实运行时修复轮次获取单个闭合窗口。
            answer = {**reply, "operations": reply["operations"] * 2}
        if three_tasks:
            data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
            assert "final_transcript" not in data["payload"]
            assert "corrections" not in data["payload"]
            index = {"概览": 2, "详述": 3}.get(data["payload"].get("edition"), 0)
            assert body["max_tokens"] == 3100 + index
            assert body["model"] == (
                "deepseek-v4-pro" if index == 0 and not revised else "deepseek-flash"
            )
            assert body["thinking"]["type"] == ("enabled" if index == 2 else "disabled")
            assert req.extensions["timeout"]["read"] == 120 + index
            if "edition" not in data["payload"]:
                refs = [a["ref"] for a in data["anchors"]]
                assert refs == [f"s{i + 1}" for i in range(len(refs))]
                attempts.append(data["anchors"][0]["location"]["original_ref"])
                if reject_page and len(attempts) == 2:
                    calls.pop()
                    return httpx.Response(429, headers={"Retry-After": "15"})
                assert len(refs) == (1 if two_pages else (3 if revised else 2))
                answer = {
                    **reply,
                    "brief_anchor_refs": refs,
                    "sections": [{**reply["sections"][0], "anchor_refs": refs}],
                }
        return httpx.Response(
            200,
            json={
                "id": f"analysis-{session}-{os.getpid()}-{len(calls)}",
                "model": calls[-1],
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"decision": "final", "output": answer}, ensure_ascii=False
                            )
                        },
                        "finish_reason": "length" if cut else "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "prompt_cache_hit_tokens": 20,
                    "prompt_cache_miss_tokens": 80,
                },
            },
        )

    recurring = three_tasks or bool(manual) or len(finals) > 1
    topics = len(finals) <= 8
    if recurring and child_task is None:
        async with database.session_factory.begin() as db:
            fixture = await db.get(LiveSession, session)
            assert fixture
            if manual or lost_overview:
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
    # 旧任务恢复须有可核实的分类账单，不能用无价目表的估算费用冒充已报告。
    tariff = chat_tariff()
    provider = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pricing, transport=httpx.MockTransport(chat), tariff=tariff
    )
    pro = DeepSeekCorrectionProvider(
        SecretStr("fixture"),
        pricing,
        model_id="deepseek-v4-pro",
        tariff=tariff,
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
            ReadingLayoutPilot.model_validate(pricing.model_dump()),
            transport=httpx.MockTransport(chat),
            tariff=tariff,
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
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(audio.close)
        cleanup.push_async_callback(provider.close)
        cleanup.push_async_callback(pro.close)
        if reading:
            cleanup.push_async_callback(reading.close)
        if finals and not unknown:
            # 历史五阶段样本绑定当时的单路由 Pro，不依赖新安装的四画像推荐值。
            await cleanup.enter_async_context(
                temporary_summary_route(
                    database,
                    34,
                    {
                        "model": "pro",
                        "thinking": True,
                        "max_tokens": 2500,
                        "timeout_seconds": 90,
                        "upgrade_chars": 0,
                        "comparisons": {},
                    },
                )
            )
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
            await cleanup.enter_async_context(
                temporary_summary_prompt(stack.prompts, "旧版 PT-010 分章汇编回归样本")
            )
        frozen = await freeze_report(stack, session)
        coverage = frozen.coverage
        if child_task:
            reply = {
                "title": "分章",
                "brief": "综合观察",
                "brief_evidence_refs": [],
                "sections": [
                    {
                        "heading": "本窗",
                        "kind": "creator_statement",
                        "text": "第一段内容",
                        "evidence_refs": [],
                    }
                ],
                "limitations": [],
            }
            state = await worker.task_worker.execute(
                task_id=child_task, dispatch_generation=1, worker_id="kill-fixture"
            )
            raise AssertionError(state)
        handler = AnalysisHandler(stack, pilot)
        router = APIRouter()
        mount_documents(router, database)
        app = FastAPI()
        app.include_router(router)
        path = f"/contents/{coverage.content_id}/live-summary"

        async def assert_published(db: AsyncSession, task_id: UUID) -> Task:
            """成功须有本次任务发布的可读版本，缺口仍来自原冻结材料。"""
            _, version = await current(db, session, coverage.content_id)
            assert version
            publisher = await db.get(Task, task_id)
            assert publisher
            assert publisher.state == "SUCCESS"
            assert publisher.result_manifest["result_version_ids"] == [str(version.id)]
            assert version.payload["task_id"] == str(task_id)
            assert version.payload["simulated"] is False
            assert version.payload["coverage"] == coverage.model_dump(mode="json")
            assert version.payload["view"]["sections"]
            assert version.payload["view"]["citations"]
            return publisher

        async def audit_summary(db: AsyncSession) -> dict[str, Any]:
            from finintel.recording.closeout_audit import inspect_session

            live = await db.get(LiveSession, session)
            assert live
            audit = await inspect_session(db, live, "douyin")
            assert "原始语句" not in str(audit)
            result: dict[str, Any] = audit["整场总结"]
            return result

        async def execute(live: bool) -> None:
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
            if not live and finals and not unknown and reply is finals[0]:
                # 旧树回归必须从已入队的历史任务开始。新场次不再由扫描器派发 PT-004。
                await worker.runtime.create_task(
                    TaskDraft(
                        kind="live.summary" if recurring else "live.analysis",
                        handler="live.analysis",
                        queue="batch_analysis",
                        workflow_key="transcript_final_v1",
                        workflow_version="1",
                        scope_key=str(session),
                        node_id="PT-004",
                        content_id=coverage.content_id,
                        semantic_inputs={
                            "session_id": str(session),
                            "code": "PT-004",
                            "digest": frozen.digest,
                            "page": 0,
                            "base": None,
                        },
                        config_signature="live-analysis-tree-v4",
                        external_side_effects=True,
                    )
                )
            task = await handler.scan(worker.runtime, live=live, selected=session)
            assert task
            if three_tasks and not calls:
                # 排队后发布新策略：已入队页仍使用前一版，下一业务任务读取新版。
                async with database.session_factory.begin() as db:
                    current_policy = await db.scalar(
                        select(Setting).where(Setting.key == POLICY_KEY)
                    )
                    assert current_policy
                    value = json.loads(json.dumps(current_policy.value))
                    value["revision"] = 72
                    value["policy"]["routes"]["PT-010"]["profiles"]["chapter_page"]["model"] = (
                        "flash"
                    )
                    current_policy.value = value
            created_ids = sorted((await queued()) - before)
            assert created_ids, (await worker.runtime.get_task(task)).task.result_manifest.get(
                "failure"
            )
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
                    generation = 1
                    if kill_worker and inputs.get("request_key") == "chapter_page:0":
                        child = await asyncio.create_subprocess_exec(
                            sys.executable,
                            "-c",
                            "import asyncio,sys; from uuid import UUID; "
                            "from test_analysis_pipeline import crash_worker; "
                            "asyncio.run(crash_worker(UUID(sys.argv[1]),UUID(sys.argv[2])))",
                            str(session),
                            str(task_id),
                            stdout=asyncio.subprocess.PIPE,
                        )
                        try:
                            assert child.stdout
                            assert (
                                await asyncio.wait_for(child.stdout.readline(), 30)
                                == b"checkpoint committed\n"
                            )
                        finally:
                            if child.returncode is None:
                                child.kill()
                            exit_code = await child.wait()
                        assert exit_code == -signal.SIGKILL
                        async with database.session_factory.begin() as db:
                            attempt = await db.scalar(
                                select(TaskAttempt).where(TaskAttempt.task_id == task_id)
                            )
                            assert attempt
                            # 恢复器按 PG 时钟判断过期，本机与临时数据库可能存在时差。
                            attempt.lease_expires_at = (
                                await db.execute(select(func.clock_timestamp()))
                            ).scalar_one()
                        manager = RecoveryManager(
                            database,
                            worker.runtime,
                            ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"], app=worker.app),
                            dispatch_reconcile_seconds=1,
                        )
                        assert (await manager.recover_expired_leases(task_id=task_id))[:3] == (
                            1,
                            1,
                            0,
                        )
                        generation = (
                            await worker.runtime.retry_now(task_id)
                        ).task.dispatch_generation
                    status = await worker.task_worker.execute(
                        task_id=task_id,
                        dispatch_generation=generation,
                        worker_id="offline-analysis",
                    )
                    if kill_worker and inputs.get("request_key") == "chapter_page:1":
                        assert attempts == [str(coverage.lines[1].anchor_id)]
                    if reject_page and inputs.get("request_key") == "chapter_page:1":
                        assert status == "failed:ANALYSIS_FAILED"
                        failed_task = (await worker.runtime.get_task(task_id)).task
                        assert (
                            len(
                                failed_task.result_manifest["workflows"]["summary-v1"].get(
                                    "steps", {}
                                )
                            )
                            == 0
                        )
                        retry = await worker.runtime.retry_now(task_id)
                        status = await worker.task_worker.execute(
                            task_id=task_id,
                            dispatch_generation=retry.task.dispatch_generation,
                            worker_id="restarted-worker",
                        )
                        assert attempts[0] != attempts[1]
                        assert attempts[1:] == [attempts[1]] * 2
                    if status == "failed:ANALYSIS_FAILED" and not recurring and not calls:
                        rejected = (await worker.runtime.get_task(task_id)).task
                        assert not reject_once
                        assert rejected.state == "RETRY_WAITING", rejected.result_manifest.get(
                            "failure"
                        )
                        assert (
                            rejected.result_manifest["failure"]["side_effect_state"] == "not_sent"
                        )
                        retry = await worker.runtime.retry_now(task_id)
                        assert retry.task.dispatch_generation == 2
                        status = await worker.task_worker.execute(
                            task_id=task_id, dispatch_generation=2, worker_id="offline-recovery"
                        )
                    if cut:
                        assert status == "failed:SUMMARY_TRUNCATED"
                        continue
                    assert status == "completed:SUCCESS", (
                        status,
                        len(calls),
                        (await worker.runtime.get_task(task_id)).task.result_manifest.get(
                            "failure"
                        ),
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
            if three_tasks:
                for i, headings in enumerate(
                    (["本窗"], ["结论｜判断", "专题｜条件", "要点｜补充"], ["详述｜主线｜过程"])
                ):
                    ref = "s1" if i else str(coverage.lines[0].anchor_id)
                    reply = {
                        "title": "综合观察",
                        "brief": "归纳讨论",
                        "brief_anchor_refs": [ref],
                        "brief_evidence_refs": [],
                        "sections": [
                            {
                                "heading": h,
                                "kind": "creator_statement",
                                "text": h + "的独立描述",
                                "anchor_refs": [ref],
                                "evidence_refs": [],
                            }
                            for h in headings
                        ],
                        "limitations": [],
                    }
                    if lost_overview and i == 1:
                        from finintel.live_reprocess import LiveReprocessRequest, reprocess
                        from finintel.runtime.errors import RerunNotAllowed
                        from finintel.runtime.service import ClaimedAttempt

                        # 模拟概览已发送但丢失响应。持久化真实挂起状态和临时库对账凭据。
                        held_id = await handler.scan(worker.runtime, live=False, selected=session)
                        assert held_id
                        claim = await worker.runtime.claim(
                            task_id=held_id, dispatch_generation=1, worker_id="lost-overview"
                        )
                        assert isinstance(claim, ClaimedAttempt)
                        async with database.session_factory.begin() as db:
                            lost = AgentRun(
                                agent_kind="PT-010",
                                task_attempt_id=claim.attempt_id,
                                model_snapshot={"provider": "fake", "request_profile": "overview"},
                                input_manifest={},
                                state="UNKNOWN_EXTERNAL",
                            )
                            db.add(lost)
                            await db.flush()
                            lost_id = lost.id
                        pending = await stack.budgets.reserve(
                            request_key=str(uuid4()), amount=Decimal("0.001"), agent_run_id=lost_id
                        )
                        assert isinstance(pending, BudgetReservation)
                        await stack.budgets.mark_submitted(pending.id)
                        await stack.budgets.mark_unknown(pending.id)
                        await worker.runtime.fail_attempt(
                            claim,
                            code="UNKNOWN_EXTERNAL_EFFECT",
                            reason="离线模拟响应丢失",
                            retryable=True,
                            side_effect_state="unknown",
                        )
                        request = LiveReprocessRequest(stage="summary")
                        with pytest.raises(RerunNotAllowed):
                            await reprocess(worker.runtime, session, request)
                        await stack.budgets.reconcile_unknown(
                            pending.id,
                            actual_amount=Decimal("0.00058"),
                            provider="fixture",
                            provider_request_id=str(uuid4()),
                            pricing_snapshot={},
                            usage={},
                            simulated=False,
                        )
                        with pytest.raises(RerunNotAllowed):
                            await reprocess(worker.runtime, session, request)
                        assert (await client.get(path)).status_code == 204
                        await execute(False)
                        recovered = (await client.get(path)).json()
                        assert LOCAL_ASSEMBLY_NOTE in recovered["limitations"]
                        async with database.session() as db:
                            publisher = await assert_published(db, UUID(recovered["task_id"]))
                            assert publisher.result_manifest["source_task_id"] == str(held_id)
                            assert not publisher.result_manifest["run_ids"]
                            receipt_summary = await audit_summary(db)
                            assert receipt_summary["本轮可读"]
                            assert receipt_summary["冻结材料"]["本地汇编"]
                        assert (
                            await worker.runtime.get_task(held_id)
                        ).task.state == "RETRY_WAITING"
                        assert not await handler.scan(worker.runtime, live=False, selected=session)
                        preview = await reprocess(worker.runtime, session, request)
                        assert "复用本场" in preview.impact
                        assert "分别调用模型" in preview.cost
                        receipt = await reprocess(
                            worker.runtime,
                            session,
                            request.model_copy(update={"confirm": preview.digest}),
                        )
                        assert receipt.task_id
                        assert receipt.task_id != held_id
                        with pytest.raises(RerunNotAllowed, match="处理中的任务"):
                            await reprocess(worker.runtime, session, request)
                        assert len(calls) == 1
                        return
                    if i == 0 and two_pages:
                        from finintel.timeline.progress import read_progress as read_stage

                        await execute(False)
                        async with database.session() as db:
                            waiting = await read_stage(db, session, coverage.content_id)
                            assert waiting.summary_state == "WAITING"
                            assert waiting.summary_wait_reason == "CONTINUE"
                            incomplete = await audit_summary(db)
                            assert not incomplete["本轮可读"]
                            assert incomplete["冻结材料"] is None
                            assert waiting.summary_idle_seconds is not None
                            assert waiting.summary_idle_seconds >= 0
                    parallel_layout = i in (0, 2) and not two_pages
                    if parallel_layout:
                        # 首次分章与详述接续、执行和发布期间，排版任务不改变原文、摘要和费用。
                        layout_id = uuid4()
                        async with database.session_factory.begin() as db:
                            db.add(
                                Task(
                                    id=layout_id,
                                    kind="transcript.reading_layout",
                                    content_id=coverage.content_id,
                                    state="QUEUED",
                                    idempotency_key=str(uuid4()),
                                )
                            )
                    await execute(False)
                    if i < 2:
                        assert (await client.get(path)).status_code == 204
                    if parallel_layout:
                        async with database.session_factory.begin() as db:
                            layout = await db.get(Task, layout_id)
                            assert layout
                            layout.state = "SUCCESS"
                assert not await handler.scan(worker.runtime, live=False, selected=session)
                total_calls = 4 if two_pages else 3
                assert len(calls) + int(kill_worker) == total_calls
                view = (await client.get(path)).json()
                assert view["gaps"] == [item.model_dump(mode="json") for item in coverage.gaps]
                assert view["partial"] == coverage.partial
                assert [s["heading"] for s in view["sections"]] == [
                    "结论｜判断",
                    "专题｜条件",
                    "要点｜补充",
                    "详述｜主线｜过程",
                ]
                async with database.session() as db:
                    rows = list(
                        await db.scalars(
                            select(Task)
                            .where(
                                Task.content_id == coverage.content_id, Task.kind == "live.summary"
                            )
                            .order_by(Task.created_at)
                        )
                    )
                    assert [t.input_manifest["semantic_inputs"]["summary_stage"] for t in rows] == [
                        *(["chapters"] * (2 if two_pages else 1)),
                        "overview",
                        "detail",
                    ]
                    assert all(t.state == "SUCCESS" for t in rows)
                    assert all(not t.result_manifest.get("result_version_ids") for t in rows[:-1])
                    assert view["task_id"] == str(rows[-1].id)
                    await assert_published(db, rows[-1].id)
                    audit = await audit_summary(db)
                    assert audit["本轮可读"]
                    proof = audit["冻结材料"]
                    assert proof["当前版次"] == 1
                    assert proof["首版落库毫秒"] == proof["当前版落库毫秒"]
                    assert proof["首版落库毫秒"] >= 0
                    assert not proof["本地汇编"]
                    assert proof["缺口数"] == len(coverage.gaps)
                    ledger = list(
                        await db.scalars(
                            select(UsageLedger)
                            .join(
                                UsageReservation, UsageReservation.id == UsageLedger.reservation_id
                            )
                            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                            .where(TaskAttempt.task_id.in_([t.id for t in rows]))
                        )
                    )
                    assert len(ledger) == total_calls
                    assert (
                        sum(item.native_amount for item in ledger)
                        == Decimal("0.00058") * total_calls
                    )
                    assert all(item.usage["cache_hit_input_tokens"] == 20 for item in ledger)
                    assert all(item.usage["cache_miss_input_tokens"] == 80 for item in ledger)
                    assert len(view["citations"]) == len(coverage.lines)
                    prior_runs: list[str] = []
                    for t, profile in zip(
                        rows,
                        (["chapter_page"] * (2 if two_pages else 1) + ["overview", "detail"]),
                        strict=True,
                    ):
                        steps = t.result_manifest["workflows"]["summary-v1"]["steps"]
                        key = t.input_manifest["semantic_inputs"]["request_key"]
                        assert key.startswith(profile + ":")
                        if key == "chapter_page:1":
                            spec = t.input_manifest["semantic_inputs"]
                            assert spec["previous_task"] == spec["stage_root"] == str(rows[0].id)
                            assert rows[0].result_manifest["next_request"] == key
                            assert rows[0].result_manifest["output"]
                        checkpoint = steps[key]
                        assert t.result_manifest["run_ids"] == [checkpoint["run_id"]]
                        assert t.result_manifest["run_id"] == checkpoint["run_id"]
                        assert t.result_manifest["source_runs"] == prior_runs
                        prior_runs.append(checkpoint["run_id"])
                        assert len(steps) == (2 if key == "chapter_page:1" else 1)
                        run = await db.get(AgentRun, UUID(checkpoint["run_id"]))
                        assert run
                        assert run.model_snapshot["request_profile"] == profile
                        assert run.model_snapshot["policy_revision"] == (
                            71 if profile == "chapter_page" else 72
                        )
                        assert (
                            run.model_snapshot["policy_revision"]
                            == t.input_manifest["chat_policy"]["revision"]
                        )
                if not two_pages:
                    from test_coverage_db import seed_ended

                    # 首版之后先只收到录像时长，不能重付。随后补片进入校对交接窗口。
                    async with database.session_factory.begin() as db:
                        _, first = await current(db, session, coverage.content_id)
                        assert first
                        run_row = await db.scalar(
                            select(RecordingRun).where(RecordingRun.session_id == session)
                        )
                        assert run_row
                        run_row.process_info = {
                            **run_row.process_info,
                            "last_end_ms": 4000,
                            "audio_review_v1": {
                                "late_tail_v1": True,
                                "state": "APPENDED",
                                "audio_end_ms": 4000,
                            },
                        }
                        live = await db.get(LiveSession, session)
                        assert live
                        setting = await db.scalar(
                            select(Setting).where(
                                Setting.key == CREATOR_PREFIX + str(live.creator_id)
                            )
                        )
                        assert setting
                        setting.value = {
                            "settings": {**setting.value["settings"], "correction": True},
                            "since": {
                                **setting.value["since"],
                                "correction": live.created_at.isoformat(),
                            },
                        }
                    assert not await handler.scan(worker.runtime, live=False, selected=session)
                    await seed_ended(database, ((3000, 4000, "尾声"),), append_to=session)
                    assert not await handler.scan(worker.runtime, live=False, selected=session)
                    assert len(calls) == 3
                    tail = (await freeze_report(stack, session)).coverage.lines[-1]
                    async with database.session_factory.begin() as db:
                        segment = await db.scalar(
                            select(TranscriptSegment).where(
                                TranscriptSegment.content_id == coverage.content_id,
                                TranscriptSegment.sequence_no == 2,
                            )
                        )
                        assert segment
                        tail_doc = Document(kind="transcript", content_id=coverage.content_id)
                        db.add(tail_doc)
                        await db.flush()
                        correction = DocumentVersion(
                            document_id=tail_doc.id,
                            revision=1,
                            origin="ai",
                            body="尾声。",
                            schema_version="1",
                            input_hash="e" * 64,
                        )
                        db.add(correction)
                        await db.flush()
                        tail_doc.current_version_id = correction.id
                        segment.corrected_document_id = tail_doc.id
                        db.add(
                            VersionCitation(
                                version_id=correction.id, anchor_id=tail.anchor_id, position=0
                            )
                        )
                        db.add(
                            VersionInput(
                                version_id=correction.id,
                                input_version_id=tail.raw_version_id,
                                role="raw_asr",
                            )
                        )
                    revised = True
                    coverage = (await freeze_report(stack, session)).coverage
                    assert len(coverage.lines) == 3
                    assert coverage.lines[-1].text == "尾声。"
                    for headings in (
                        ["本窗"],
                        ["结论｜判断", "专题｜条件", "要点｜补充"],
                        ["详述｜主线｜过程"],
                    ):
                        reply = {
                            **reply,
                            "sections": [
                                {**reply["sections"][0], "heading": h, "text": h + "及尾声"}
                                for h in headings
                            ],
                        }
                        await execute(False)
                    assert not await handler.scan(worker.runtime, live=False, selected=session)
                    assert len(calls) == 6
                    async with database.session() as db:
                        _, revised_head = await current(db, session, coverage.content_id)
                        assert revised_head
                        assert revised_head.parent_version_id == first.id
                        assert revised_head.revision == 2
                        assert await db.get(DocumentVersion, first.id)
                        await assert_published(db, UUID(revised_head.payload["task_id"]))
                        audit = await audit_summary(db)
                        assert audit["本轮可读"]
                        assert audit["冻结材料"]["当前版次"] == 2
                    assert len((await client.get(path)).json()["citations"]) == 3
                return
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
                            "local_key": "window",
                            "entry": {
                                "heading": "样本",
                                "summary": "。".join(by_id[str(key)] for key in window.anchor_ids)[
                                    :120
                                ],
                                "anchor_refs": list(map(str, window.anchor_ids)),
                                "state": "closed",
                            },
                        }
                    ],
                    "continuity_notes": [],
                }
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
                # 无效输出触发一次预算内修复；两次响应均结算，摘录自身不得再外呼。
                if manual:
                    assert len(calls) == (2 if manual == "ANALYSIS_FAILED" else 1)
                before_excerpt = len(calls)
                await execute(True)
                if manual:
                    assert len(calls) == before_excerpt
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
                    await execute(False)
                if repeat_cut:
                    cut = False
                    await execute(False)
                    first = (await client.get(path)).json()
                    async with database.session() as db:
                        await assert_published(db, UUID(first["task_id"]))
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
                    await execute(False)
                    async with database.session() as db:
                        _, updated = await current(db, session, coverage.content_id)
                        assert updated
                        assert updated.parent_version_id == old_id
                        await assert_published(db, UUID(updated.payload["task_id"]))
                        # task_id 由读取层绑定本次发布任务，不写入历史报告的 view。
                        assert updated.payload["view"] == {**first, "task_id": None}
                    reprojected = (await client.get(path)).json()
                    assert reprojected["task_id"] == updated.payload["task_id"]
                    assert reprojected == {**first, "task_id": reprojected["task_id"]}
                assert not await handler.scan(worker.runtime, live=False, selected=session)
                assert set(calls) == {"deepseek-flash", "deepseek-v4-pro"}
                # 另计一次已结算的 PT-003 重复操作修复。
                assert calls.count("deepseek-flash") == count + len(finals) + 1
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
                    await execute(False)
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
            repairs = int(manual == "ANALYSIS_FAILED")
            assert len(calls) == count + repairs + len(windows(coverage)) + summaries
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
                publisher = await assert_published(db, UUID(view["task_id"]))
                assert publisher.kind == ("live.summary" if recurring else "live.analysis")
                assert publisher.input_manifest["semantic_inputs"]["code"] == "PT-010"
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
                # PT-004 历史结果仍可读取，但 ADR-261 明确禁止为它新建 A/B。
                with pytest.raises(ValueError, match="真实 A/B"):
                    ReviewWrite(
                        task_code="PT-004",
                        mode="provider",
                        source_run_id=uuid4(),
                        baseline_version_id=uuid4(),
                        candidate_version_id=uuid4(),
                        max_cost_cny=Decimal("2"),
                    )
                for code, sample in (("PT-003", delta), ("PT-010", reply)):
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
                    assert status == "completed:SUCCESS", (status, len(calls))
                    if request.stage == "summary":
                        async with database.session() as db:
                            await assert_published(db, receipt.task_id)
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
