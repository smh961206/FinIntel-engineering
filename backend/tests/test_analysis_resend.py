"""M1-07 任务对账和一次性重发授权。使用合成账本及预算等待，不访问供应商。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentOutcomeKind
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from test_worker_charge_resume_stages import _stage

PG: type[Dialect] = postgresql.dialect


@pytest.mark.parametrize(
    "fault",
    [
        "reported",
        "no_approval",
        "different",
        "simulated",
        "older",
        "other_agent",
        "no_audit",
        "missing",
        "sibling",
        "twice",
        "unknown",
        "approved",
        "fresh",
    ],
)
def test_timeline_requires_single_bound_reconciled_approval(
    fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, agent = MagicMock(), MagicMock()
    db = Mock(spec=AsyncSession)
    agent.database.session.return_value.__aenter__.return_value = db
    agent.run = AsyncMock(
        return_value=SimpleNamespace(
            kind=AgentOutcomeKind.WAITING_BUDGET,
            reason="budget_waiting",
            trace=SimpleNamespace(reservation_ids=(), cost_unknown=False),
        )
    )
    handler = _stage("PT-003", ctx, agent, monkeypatch)
    ctx.claim.attempt_no = 3
    task = ctx.runtime.get_task.return_value.task
    ledger = uuid4()
    if fault not in {"fresh", "no_approval"}:
        task.result_manifest["resend_ledger_id"] = str(uuid4() if fault == "different" else ledger)
    rows = [
        (
            "unknown" if fault == "unknown" else "settled",
            ledger,
            "reported" if fault == "reported" else "reconciled",
            fault != "simulated",
            1 if fault == "older" else 2,
            "PT-010" if fault == "other_agent" else "PT-003",
        )
    ]
    if fault in {"missing", "fresh"}:
        rows.clear()
    elif fault == "sibling":
        rows.append(("submitted", uuid4(), "reported", True, 2, "PT-003"))
    elif fault == "twice":
        rows *= 2
    db.execute.side_effect = [[], rows]
    db.scalar.return_value = fault != "no_audit"
    if fault in {"approved", "fresh"}:
        assert asyncio.run(handler.execute(ctx)).state == TaskState.WAITING_BUDGET
        agent.run.assert_awaited_once()
        if fault == "approved":
            audit = db.scalar.await_args.args[0].compile(dialect=PG())
            assert "live.retry_approved" in audit.params.values()
            assert task.id in audit.params.values()
            assert str(ledger) in audit.params.values()
    else:
        with pytest.raises(WorkerExecutionError) as error:
            asyncio.run(handler.execute(ctx))
        assert error.value.code == "ANALYSIS_PRIOR_USAGE"
        assert not error.value.retryable
        agent.run.assert_not_awaited()
    ctx.runtime.record_side_effect_state.assert_not_awaited()


@pytest.mark.parametrize("state", ["reserved", "submitted", "unknown", "released", "settled"])
@pytest.mark.parametrize("via_tool", [False, True])
def test_manual_preview_checks_all_prior_attempts_even_without_checkpoints(
    state: str, via_tool: bool
) -> None:
    from sqlalchemy import create_engine

    from finintel.ai.scene_routing import FrozenRoute, default_route
    from finintel.db.models import Task
    from finintel.runtime.errors import RerunNotAllowed
    from finintel.timeline.manual import regeneration_resume
    from test_summary_delivery import _publication

    publisher, head, report, chapter = _publication("SUCCESS", "overview")
    report = report.model_copy(update={"prompt_versions": {"PT-010": []}})
    policy = FrozenRoute(code="PT-010", revision=1, route=default_route("PT-010")).model_dump(
        mode="json"
    )
    prior = Task(
        id=uuid4(),
        state="FAILED",
        kind="live.summary",
        result_manifest={},
        input_manifest={
            "manual_live": {"stage": "summary"},
            "chat_policy": policy,
            "semantic_inputs": {
                "code": "PT-010",
                "session_id": str(report.coverage.session_id),
                "digest": report.input_hash,
                "chapter_task_id": str(chapter.id),
                "summary_stage": "regenerate",
                "report": str(head.id),
            },
        },
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = [prior]
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS finintel")
        conn.exec_driver_sql("CREATE TABLE finintel.task_attempts (id TEXT, task_id TEXT)")
        conn.exec_driver_sql("CREATE TABLE finintel.agent_runs (id TEXT, task_attempt_id TEXT)")
        conn.exec_driver_sql("CREATE TABLE finintel.tool_calls (id TEXT, agent_run_id TEXT)")
        conn.exec_driver_sql("INSERT INTO finintel.tool_calls VALUES ('tool','a')")
        conn.exec_driver_sql(
            "CREATE TABLE finintel.usage_reservations "
            "(id TEXT, agent_run_id TEXT, tool_call_id TEXT, state TEXT)"
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.task_attempts VALUES ('old',?),('new',?),('other',?)",
            (prior.id.hex, prior.id.hex, uuid4().hex),
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.agent_runs VALUES ('a','old'),('b','new'),('c','other')"
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.usage_reservations VALUES "
            "('1',?,?,?),('2','b',NULL,'released'),('3','c',NULL,'unknown')",
            (None, "tool", state) if via_tool else ("a", None, state),
        )
        db.scalar.side_effect = conn.scalar
        preview = regeneration_resume(db, head, publisher, chapter, report, policy=policy)
        if state in {"released", "settled"}:
            meta, steps = asyncio.run(preview)
            assert meta["retry_after"] == str(prior.id)
            assert not steps
            assert "resend_ledger_id" not in meta
        else:
            with pytest.raises(RerunNotAllowed, match="先核对费用"):
                asyncio.run(preview)
    engine.dispose()


def test_approved_timeline_attempt_can_finish_while_stale_retries_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """合成审批和异步回执。旧审批不能放行另一尝试，也不能取消合法的新响应。"""
    from collections.abc import Awaitable, Callable

    from finintel.timeline import analysis

    ctx, agent = MagicMock(), MagicMock()
    db = Mock(spec=AsyncSession)
    agent.database.session.return_value.__aenter__.return_value = db
    handler = _stage("PT-003", ctx, agent, monkeypatch)
    assert isinstance(handler, analysis.AnalysisHandler)
    ctx.claim.attempt_no = 2
    task = ctx.runtime.get_task.return_value.task
    task.input_manifest = ctx.manifest
    old_ledger, paid, run, version = uuid4(), uuid4(), uuid4(), uuid4()
    task.result_manifest = {"resend_ledger_id": str(old_ledger)}
    prior = ("settled", old_ledger, "reconciled", True, 1, "PT-003")
    submitted = ("submitted", None, None, None, 2, "PT-003")
    reported = ("settled", paid, "reported", True, 2, "PT-003")
    db.scalar.return_value = True
    db.execute.side_effect = [
        [],
        [prior],
        [],  # 合法尝试进入发送前复核
        [],
        [prior],  # 租约过期后仍带旧批准，尚无新的已提交预留
        [],
        [submitted, prior],  # 预留已提交，响应仍在途
        [],
        [prior, reported],  # 响应入账后再次收到过期唤醒
    ]
    plan = asyncio.run(
        handler.plan(live=True, selected=UUID(ctx.manifest["semantic_inputs"]["session_id"]))
    )
    assert plan
    assert plan.batch
    ref = str(plan.batch.anchor_ids[0])
    request = MagicMock(task_code="PT-003")
    request.envelope.payload = {"allowed_operations": ["APPEND"]}
    monkeypatch.setattr(analysis.Plan, "request", AsyncMock(return_value=request))
    publish = AsyncMock(return_value=version)
    monkeypatch.setattr(analysis, "publish", publish)
    sent, release = asyncio.Event(), asyncio.Event()

    async def reply(
        *args: object, before_send: Callable[[], Awaitable[None]], **kwargs: object
    ) -> SimpleNamespace:
        await before_send()
        sent.set()
        await release.wait()
        entry = {"anchor_refs": [ref], "heading": "合成主题", "summary": "已确认内容"}
        return SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output={"operations": [{"op": "APPEND", "entry": entry, "local_key": "1"}]},
            trace=SimpleNamespace(
                reservation_ids=(paid,), cost_unknown=False, simulated_cost=False, agent_run_id=run
            ),
        )

    agent.run = AsyncMock(side_effect=reply)
    retry = MagicMock(task_kind=ctx.task_kind, manifest=ctx.manifest, runtime=ctx.runtime)
    retry.claim.task_id = task.id
    retry.claim.attempt_no = 3

    async def blocked() -> None:
        with pytest.raises(WorkerExecutionError) as error:
            await handler.execute(retry)
        assert error.value.code == "ANALYSIS_PRIOR_USAGE"

    async def scenario() -> None:
        async with asyncio.timeout(3):
            active = asyncio.create_task(handler.execute(ctx))
            try:
                await sent.wait()
                await blocked()
                await blocked()
                assert not active.done()
            finally:
                release.set()
                result = await active
            assert result.state == TaskState.SUCCESS
            assert result.result_manifest["side_effect_state"] == "confirmed"
            assert result.publish
            assert await result.publish(db, task) == {"result_version_ids": [str(version)]}
            await blocked()

    asyncio.run(scenario())
    agent.run.assert_awaited_once()
    publish.assert_awaited_once()
    assert publish.await_args is not None
    assert publish.await_args.kwargs["agent_run_id"] == run
    assert [c.args[1] for c in ctx.runtime.record_side_effect_state.await_args_list] == [
        "submitted",
        "confirmed",
    ]


def test_timeline_usage_requires_both_typed_supplier_flags() -> None:
    from finintel.db.models import Task
    from finintel.timeline.analysis import _may_send_analysis

    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = []
    task = Task(id=uuid4(), result_manifest={})
    assert asyncio.run(_may_send_analysis(db, task, 1, "PT-003"))
    query = db.execute.await_args.args[0].compile(dialect=PG())
    # JSONB 包含判断只接受真布尔，避免字符串 "true" 或缺失 simulated 也算真实。
    assert "finintel.usage_ledger.usage @>" in str(query)
    assert {"real_supplier_spend": True, "simulated": False} in query.params.values()


@pytest.mark.parametrize(
    "evidence", [None, "", "   ", "\t\n", "　", 123, ["fixture"], "按预留上限核对"]
)
def test_approval_needs_nonblank_operator_evidence(evidence: object) -> None:
    import json

    from sqlalchemy import create_engine

    from finintel.db.models import Task
    from finintel.timeline.analysis import _may_send_analysis
    from finintel.transcription.resend import has_resend_approval

    ledger = uuid4()
    task = Task(id=uuid4(), result_manifest={"resend_ledger_id": str(ledger)})
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = [("settled", ledger, "reconciled", True, 1, "PT-003")]
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        # 仅代替 PG 的 JSON 类型检查，批准的 WHERE 表达式仍由生产查询构造和执行。
        conn.connection.create_function(
            "jsonb_typeof",
            1,
            lambda raw: "string" if isinstance(json.loads(raw or "null"), str) else "other",
        )
        q = conn.exec_driver_sql
        q("ATTACH DATABASE ':memory:' AS finintel")
        q(
            "CREATE TABLE finintel.audit_log (id TEXT, object_id TEXT, "
            "actor TEXT, operation TEXT, changes TEXT)"
        )
        changes: dict[str, object] = {"ledger_id": str(ledger)}
        if evidence is not None:
            changes["evidence"] = evidence
        q(
            "INSERT INTO finintel.audit_log VALUES ('a',?,'operator','live.retry_approved',?)",
            (task.id.hex, json.dumps(changes)),
        )
        valid = json.dumps({"ledger_id": str(ledger), "evidence": "已有对账"})
        q(
            "INSERT INTO finintel.audit_log VALUES "
            "('b',?,'operator','live.unknown_reconciled',?), "
            "('c',?,'operator','live.retry_approved',?)",
            (task.id.hex, valid, uuid4().hex, valid),
        )
        db.scalar.side_effect = conn.scalar
        approved = asyncio.run(_may_send_analysis(db, task, 2, "PT-003"))
        expected = isinstance(evidence, str) and bool(evidence.strip())
        assert approved is expected
        # ASR、校对、分段的重发核验也不能把非文本或空白当作人工核对依据。
        assert asyncio.run(has_resend_approval(db, task.id, ledger)) is expected
    engine.dispose()


def test_not_sent_requires_a_single_released_request_on_current_attempt() -> None:
    """失败处理只能解除本次明确拒绝的提交标记。"""
    from sqlalchemy import create_engine

    from finintel.runtime.service import ClaimedAttempt, TaskRuntime

    claim = ClaimedAttempt(uuid4(), uuid4(), 2, 2, 2, "fixture", {}, 0, "analysis")
    db = AsyncMock(spec=AsyncSession)
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        db.execute.side_effect = conn.execute
        q = conn.exec_driver_sql
        q("ATTACH DATABASE ':memory:' AS finintel")
        q("CREATE TABLE finintel.task_attempts (id TEXT, task_id TEXT)")
        q("CREATE TABLE finintel.agent_runs (id TEXT, task_attempt_id TEXT, state TEXT)")
        q("CREATE TABLE finintel.tool_calls (id TEXT, agent_run_id TEXT)")
        q("CREATE TABLE finintel.usage_ledger (id TEXT, reservation_id TEXT)")
        q(
            "CREATE TABLE finintel.usage_reservations "
            "(id TEXT, agent_run_id TEXT, tool_call_id TEXT, state TEXT)"
        )
        q(
            "INSERT INTO finintel.task_attempts VALUES (?,?), ('old',?)",
            (claim.attempt_id.hex, claim.task_id.hex, claim.task_id.hex),
        )
        q(
            "INSERT INTO finintel.agent_runs VALUES "
            "('a',?,'RETRYABLE_FAILURE'), ('b','old','RETRYABLE_FAILURE')",
            (claim.attempt_id.hex,),
        )
        q("INSERT INTO finintel.tool_calls VALUES (?,'a')", (uuid4().hex,))
        q("INSERT INTO finintel.usage_reservations VALUES ('prior','b',NULL,'released')")
        check = TaskRuntime._released_before_send
        assert not asyncio.run(check(db, claim))
        q("INSERT INTO finintel.usage_reservations VALUES ('current','a',NULL,'released')")
        assert asyncio.run(check(db, claim))
        for change in (
            "UPDATE finintel.agent_runs SET state='UNKNOWN_EXTERNAL'",
            "UPDATE finintel.usage_reservations SET state='unknown' WHERE id='prior'",
            "UPDATE finintel.usage_reservations SET state='submitted' WHERE id='current'",
            "UPDATE finintel.usage_reservations SET agent_run_id=NULL, "
            "tool_call_id=(SELECT id FROM finintel.tool_calls) WHERE id='current'",
            "INSERT INTO finintel.usage_ledger VALUES (hex(randomblob(16)),'current')",
            "INSERT INTO finintel.usage_reservations VALUES ('second','a',NULL,'released')",
        ):
            savepoint = conn.begin_nested()
            q(change)
            assert not asyncio.run(check(db, claim)), change
            savepoint.rollback()
    engine.dispose()
