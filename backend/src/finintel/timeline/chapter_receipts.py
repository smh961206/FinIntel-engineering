"""PT-010 当次分章补引前，只读核对本页运行与已结算的实际调用。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentRequest, AgentTrace
from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import ClaimedAttempt


async def chapter_receipts_match(
    db: AsyncSession, claim: ClaimedAttempt, request: AgentRequest, trace: AgentTrace
) -> bool:
    if (
        trace.cost_unknown
        or trace.simulated_cost
        or trace.repair_attempts != 1
        or trace.rounds != 2
        or len(trace.reservation_ids) != trace.rounds
        or len(set(trace.reservation_ids)) != trace.rounds
    ):
        return False
    rows = (
        await db.execute(
            select(
                UsageReservation.id, UsageReservation.state, UsageLedger.quality, UsageLedger.usage
            )
            .select_from(AgentRun)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                TaskAttempt.task_id == claim.task_id,
                TaskAttempt.id == claim.attempt_id,
                AgentRun.id == trace.agent_run_id,
                AgentRun.agent_kind == "PT-010",
                AgentRun.state == "FAILED",
                AgentRun.model_snapshot["request_profile"].astext == "chapter_page",
                AgentRun.input_manifest["envelope_hash"].astext
                == canonical_sha256(request.envelope.model_dump(mode="json")),
            )
        )
    ).all()
    # 不预筛预留或账本状态，避免漏掉同一运行的未决请求。
    return (
        len(rows) == trace.rounds
        and {row[0] for row in rows} == set(trace.reservation_ids)
        and all(
            state == "settled"
            and quality == "reported"
            and isinstance(usage, dict)
            and usage.get("real_supplier_spend") is True
            and (
                usage.get("finish_reason") == "stop"
                or (key == trace.reservation_ids[0] and usage.get("finish_reason") == "length")
            )
            for key, state, quality, usage in rows
        )
    )
