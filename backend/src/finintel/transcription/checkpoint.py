"""以不可变费用账本中的摘要核验 ASR 响应。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Nullable, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import ASRResponse
from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.errors import RuntimeErrorBase
from finintel.runtime.worker import ExecutionContext

from .resend import has_resend_approval

KEY = "asr_response_v1"
DIGEST = "asr_response_sha256"
type Receipt = tuple[ASRResponse, UUID, UUID]


async def stage(context: ExecutionContext, response: ASRResponse, run_id: UUID) -> str | None:
    """先保存待核验响应。无有效权限时仍由调用方独立结算已发生费用。"""
    claim = context.claim
    async with context.runtime.database.session_factory.begin() as db:
        task = await db.get(Task, claim.task_id, with_for_update=True)
        attempt = await db.get(TaskAttempt, claim.attempt_id)
        try:
            await context.runtime._require_attempt_authority(db, task, attempt, claim)
        except RuntimeErrorBase:
            return None
        assert task
        if task.input_manifest != context.manifest or KEY in task.result_manifest:
            return None
        data = {
            "response": response.model_dump(mode="json"),
            "run_id": str(run_id),
            "task_id": str(task.id),
            "attempt_id": str(claim.attempt_id),
            "fence": claim.fence,
            "generation": claim.dispatch_generation,
            "input_hash": canonical_sha256(task.input_manifest),
        }
        task.result_manifest = {**task.result_manifest, KEY: data}
        return canonical_sha256(data)


async def receipt(
    db: AsyncSession, task: Task, current: TaskAttempt, *, recovering: bool = False
) -> Receipt | None:
    """持任务锁检查全任务的已报告费用。即使检查点被移除也不得回退到重新发送。"""
    history = (
        await db.execute(
            select(TaskAttempt, AgentRun, UsageReservation, Nullable(UsageLedger))
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == task.id)
            .with_for_update(of=(TaskAttempt, AgentRun, UsageReservation))
        )
    ).all()
    rows = []
    approvals: dict[int, UUID] = {}
    unfinished = False
    for attempt, run, reservation, ledger in history:
        if ledger is None and reservation.state == "released":
            continue
        if (
            recovering
            and attempt.id == current.id
            and ledger is None
            and reservation.state in ("reserved", "submitted", "unknown")
        ):
            # 当前失联尝试由 lost.py 在同一事务撤回未提交预留或标记未知。
            unfinished = True
            continue
        if ledger is None or reservation.state != "settled":
            raise ValueError("识别仍有未决预留或缺少结算凭据")
        if ledger.quality == "reported":
            rows.append((attempt, run, reservation, ledger))
            continue
        spec = task.input_manifest["semantic_inputs"]
        simulated = str(spec["signature"]).startswith("pcm16-v1:fake:")
        if (
            ledger.quality != "reconciled"
            or attempt.task_id != task.id
            or run.task_attempt_id != attempt.id
            or reservation.agent_run_id != run.id
            or ledger.reservation_id != reservation.id
            or not isinstance(ledger.usage, dict)
            or ledger.usage.get("simulated") is not simulated
            or ledger.usage.get("real_supplier_spend") is not (not simulated)
            or ledger.provider != ("fake" if simulated else "deepseek")
            or run.agent_kind != "asr"
            or run.input_manifest != spec
            or not isinstance(run.model_snapshot, dict)
            or run.model_snapshot.get("simulated") is not simulated
            or run.model_snapshot.get("signature") != spec["signature"]
        ):
            raise ValueError("识别费用来源或对账凭据不符")
        if not simulated:
            if attempt.attempt_no in approvals:
                raise ValueError("同一识别尝试存在多笔对账")
            approvals[attempt.attempt_no] = ledger.id
    if unfinished and rows:
        raise ValueError("识别回执与未决预留并存")
    if not rows and (recovering or KEY not in task.result_manifest):
        if not recovering and approvals:
            if current.task_id != task.id or max(approvals) != current.attempt_no - 1:
                raise ValueError("识别批准与本任务上一次尝试不符")
            # 领取已消费 asr_resend_ledger_id。真实外呼仍需同任务、同账本的原人工批准。
            # Fake 由 reschedule_asr 单独核准，不借用真实费用记录。
            for ledger_id in approvals.values():
                if not await has_resend_approval(db, task.id, ledger_id):
                    raise ValueError("已对账但缺少本任务的重发批准")
        return None
    data = task.result_manifest.get(KEY)
    if len(rows) != 1 or not isinstance(data, dict):
        raise ValueError("缺少唯一的已结算响应")
    attempt, run, reservation, ledger = rows[0]
    response = verify_response(
        task, current, attempt, run, reservation, ledger, recovering=recovering
    )
    original = attempt.id == current.id
    if original and run.state == "RUNNING":
        # 结算成功后、结束 AgentRun 之前进程失联。
        run.state = "VALIDATED"
        run.finished_at = datetime.now(UTC)
    elif (
        recovering
        and original
        and task.state == current.state == "RUNNING"
        and task.control == "none"
        and task.result_manifest.get("side_effect_state") == "submitted"
        and run.state in ("FAILED", "UNKNOWN_EXTERNAL")
        and run.finished_at is not None
        and (reservation.request_key or "").startswith(f"asr:{current.id}:")
        and ledger.entry_key == f"{reservation.request_key}:settle"
    ):
        # 结算事务提交后、调用方收到结果前取消，finally 可能先写入失败或未知。
        # 仅在回收当前失联尝试时按上方已核验的原响应和正式结算更正，保留结束时间。
        run.state = "VALIDATED"
    if run.state != "VALIDATED" or not run.finished_at:
        raise ValueError("识别运行未核验")
    return response, run.id, ledger.id


def valid_call_evidence(response: ASRResponse) -> bool:
    """摘要只能证明落盘内容未变，还要核对单次或一次增益恢复的逐笔证据。"""
    if (
        not (response.provider_request_id or "").strip()
        or response.actual_cost is None
        or response.actual_cost < 0
        or not (response.cost_currency or "").strip()
    ):
        return False
    if not response.attempts:
        return response.usage.requests == 1
    if response.simulated or len(response.attempts) != 2 or response.usage.requests != 2:
        return False
    first, second = response.attempts
    return (
        (first.role, first.preprocessing, first.outcome) == ("initial", "pcm16-v1", "empty")
        and (second.role, second.preprocessing) == ("empty_recovery", "gain-v1")
        and second.outcome == ("text" if response.text.strip() else "empty")
        and bool(first.provider_request_id.strip())
        and first.provider_request_id.strip() != second.provider_request_id.strip()
        and second.provider_request_id == response.provider_request_id
        and first.usage.requests == second.usage.requests == 1
        and first.duration_seconds == second.duration_seconds == response.duration_seconds
        and first.usage.audio_seconds + second.usage.audio_seconds == response.usage.audio_seconds
        and first.cost_currency == second.cost_currency == response.cost_currency
        and first.actual_cost >= 0
        and second.actual_cost >= 0
        and first.actual_cost + second.actual_cost == response.actual_cost
    )


def verify_response(
    task: Task,
    current: TaskAttempt,
    attempt: TaskAttempt,
    run: AgentRun,
    reservation: UsageReservation,
    ledger: UsageLedger,
    *,
    recovering: bool,
) -> ASRResponse:
    """调用方已验证账本唯一性。只核对响应来源和内容，不改变任何状态。"""
    data = task.result_manifest[KEY]
    response = ASRResponse.model_validate(data["response"])
    spec = task.input_manifest["semantic_inputs"]
    if not isinstance(spec, dict):
        raise ValueError("任务输入无效")
    signature = str(spec.get("signature"))
    provider = "fake" if signature.startswith("pcm16-v1:fake:") else "deepseek"
    if not signature.startswith(f"pcm16-v1:{provider}:"):
        raise ValueError("识别配置不合法")
    simulated = provider == "fake"
    original = attempt.id == current.id
    if (
        current.task_id != task.id
        or attempt.task_id != task.id
        or run.task_attempt_id != attempt.id
        or reservation.agent_run_id != run.id
        or ledger.reservation_id != reservation.id
        or ledger.quality != "reported"
        or not isinstance(ledger.usage, dict)
        or not isinstance(run.model_snapshot, dict)
        or ledger.usage.get(DIGEST) != canonical_sha256(data)
        or data["task_id"] != str(task.id)
        or data["attempt_id"] != str(attempt.id)
        or data["run_id"] != str(run.id)
        or data["fence"] != attempt.fence
        or data["generation"] != attempt.dispatch_generation
        or data["input_hash"] != canonical_sha256(task.input_manifest)
        or task.dispatch_generation != current.dispatch_generation
        or (original and not recovering)
        or (
            not original
            and (
                attempt.state != "LOST"
                or attempt.fence >= current.fence
                or attempt.dispatch_generation >= current.dispatch_generation
            )
        )
        or run.agent_kind != "asr"
        or run.input_manifest != spec
        or run.model_snapshot.get("signature") != spec["signature"]
        or run.model_snapshot.get("simulated") is not simulated
        or reservation.state != "settled"
        or ledger.provider != provider
        or ledger.usage.get("simulated") is not simulated
        or ledger.usage.get("real_supplier_spend") is not (not simulated)
        or any(ledger.usage.get(k) != v for k, v in response.usage.model_dump(mode="json").items())
        or ledger.native_amount != response.actual_cost
        or ledger.native_currency != response.cost_currency
        or response.simulated is not simulated
        or not valid_call_evidence(response)
        or response.provider_request_id != ledger.provider_request_id
        or response.duration_seconds != Decimal(spec["audio"]["sample_count"]) / 16000
    ):
        raise ValueError("已结算响应与任务或账本不符")
    return response
