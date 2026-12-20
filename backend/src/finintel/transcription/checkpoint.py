"""以不可变费用账本中的摘要核验 ASR 响应。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import ASRResponse
from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.errors import RuntimeErrorBase
from finintel.runtime.worker import ExecutionContext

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
    rows = (
        await db.execute(
            select(TaskAttempt, AgentRun, UsageReservation, UsageLedger)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == task.id, UsageLedger.quality == "reported")
            .with_for_update(of=(TaskAttempt, AgentRun, UsageReservation))
        )
    ).all()
    if not rows and (recovering or KEY not in task.result_manifest):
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
    if run.state != "VALIDATED" or not run.finished_at:
        raise ValueError("识别运行未核验")
    return response, run.id, ledger.id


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
        ledger.usage.get(DIGEST) != canonical_sha256(data)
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
        or not response.provider_request_id
        or response.provider_request_id != ledger.provider_request_id
        or response.duration_seconds != Decimal(spec["audio"]["sample_count"]) / 16000
    ):
        raise ValueError("已结算响应与任务或账本不符")
    return response
