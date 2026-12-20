"""租约过期时，在任务和尝试行锁内核对 ASR 的提交边界。"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.invariants import release_unsubmitted_reservation
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageReservation

from .checkpoint import receipt


async def recover_asr_effect(db: AsyncSession, task: Task, attempt: TaskAttempt) -> str:
    """仅已证明未发出的请求可以重试。已结算且可核验时只重放发布。"""
    spec = task.input_manifest.get("semantic_inputs")
    if (
        task.input_manifest.get("runtime_handler") != "live_asr"
        or not isinstance(spec, dict)
        or not str(spec.get("signature")).startswith(("pcm16-v1:fake:", "pcm16-v1:deepseek:"))
        or task.dispatch_generation != attempt.dispatch_generation
    ):
        return "unknown"
    try:
        if await receipt(db, task, attempt, recovering=True):
            return "confirmed"
    except (ValueError, TypeError, KeyError):
        return "unknown"
    runs = (
        await db.scalars(
            select(AgentRun).where(AgentRun.task_attempt_id == attempt.id).with_for_update()
        )
    ).all()
    # 调用前必须先提交 AgentRun 和预留，随后持任务锁记录 submitted。
    prior = task.result_manifest.get("side_effect_state")
    error_effect = (attempt.error or {}).get("side_effect_state")
    no_intent = all(value in (None, "none", "not_sent") for value in (prior, error_effect))
    if not runs:
        return "not_sent" if no_intent else "unknown"
    run = runs[0]
    if (
        len(runs) != 1
        or run.agent_kind != "asr"
        or run.input_manifest != spec
        or run.model_snapshot.get("simulated")
        is not str(spec["signature"]).startswith("pcm16-v1:fake:")
        or run.model_snapshot.get("signature") != spec["signature"]
    ):
        return "unknown"
    reservations = (
        await db.scalars(
            select(UsageReservation)
            .where(UsageReservation.agent_run_id == run.id)
            .with_for_update()
        )
    ).all()
    if len(reservations) > 1:
        return "unknown"
    effect = "unknown"
    if not reservations:
        if no_intent:
            effect = "not_sent"
    else:
        reservation = reservations[0]
        if reservation.state == "reserved":
            # 锁住未提交预留并撤回。旧 worker 无法再将它标为 submitted。
            await release_unsubmitted_reservation(db, reservation.id)
            effect = "not_sent"
        elif reservation.state == "released":
            effect = "not_sent"
        elif reservation.state == "submitted":
            reservation.state = "unknown"
    if run.state == "RUNNING":
        run.state = "RETRYABLE_FAILURE" if effect == "not_sent" else "UNKNOWN_EXTERNAL"
        run.finished_at = datetime.now(UTC)
    return effect
