"""Lease, dispatch and dependency recovery with unknown-side-effect fencing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, Text, and_, cast, func, or_, select, tuple_

from finintel.ai.models import AgentRunState
from finintel.db.invariants import task_and_outbox
from finintel.db.models import (
    AgentRun,
    Outbox,
    Task,
    TaskAttempt,
    ToolCall,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.live_policy import STAGES
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic, TaskPayload
from finintel.runtime.queue import QueueGateway
from finintel.runtime.service import (
    SAFE_SIDE_EFFECT_STATES,
    UNKNOWN_SIDE_EFFECT_REASON,
    TaskRuntime,
)
from finintel.runtime.states import AttemptState, TaskControl, TaskState, ensure_task_transition
from finintel.transcription.lost import recover_asr_effect


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    expired_leases: int = 0
    safe_retries: int = 0
    unknown_side_effect_holds: int = 0
    attempts_cancelled: int = 0
    attempts_paused: int = 0
    lost_dispatches: int = 0
    dependencies_released: int = 0


class RecoveryManager:
    """A startup/periodic scanner; it never guesses provider-side outcomes."""

    def __init__(
        self,
        database: Database,
        runtime: TaskRuntime,
        gateway: QueueGateway,
        *,
        dispatch_reconcile_seconds: float,
        event_writer: DomainEventWriter | None = None,
    ) -> None:
        self.database = database
        self.runtime = runtime
        self.gateway = gateway
        self.dispatch_reconcile_seconds = dispatch_reconcile_seconds
        self.events = event_writer or DomainEventWriter()
        self._dispatch_after: dict[bool, tuple[datetime, uuid.UUID]] = {}

    async def recover_expired_leases(
        self, *, limit: int = 100, task_id: uuid.UUID | None = None, live_only: bool = False
    ) -> tuple[int, int, int, int, int]:
        batch = task_id is None
        candidates = await self._expired_attempt_candidates(limit, task_id, live_only)
        recovered = safe_retries = unknown_holds = cancelled = paused = 0
        for task_id, attempt_id in candidates:
            async with UnitOfWork(self.database.session_factory) as uow:
                task = await uow.session.scalar(
                    select(Task).where(Task.id == task_id).with_for_update(skip_locked=batch)
                )
                if task is None:
                    continue
                attempt = await uow.session.scalar(
                    select(TaskAttempt)
                    .where(
                        TaskAttempt.id == attempt_id,
                        TaskAttempt.task_id == task_id,
                    )
                    .with_for_update(skip_locked=batch)
                )
                if attempt is None:
                    continue
                if (
                    task.state != TaskState.RUNNING.value
                    or attempt.state != AttemptState.RUNNING.value
                    or task.dispatch_generation != attempt.dispatch_generation
                ):
                    continue
                # 使用已锁定的尝试和数据库时钟，避免查询到其他任务的租约。
                now = (await uow.session.execute(select(func.clock_timestamp()))).scalar_one()
                if attempt.lease_expires_at is None or attempt.lease_expires_at > now:
                    continue
                side_effect_state = self._side_effect_state(task, attempt)
                if (
                    task.kind == "live_segment.correct"
                    and task.input_manifest.get("runtime_handler") == "live_correct_real"
                ):
                    # 正式校对必须先提交 AgentRun，再预留、标记 submitted 和外呼。
                    # 同一业务任务所有尝试都未建模型运行，才允许恢复尚未发出的请求。
                    sent = await uow.session.scalar(
                        select(AgentRun.id)
                        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                        .where(TaskAttempt.task_id == task.id)
                        .limit(1)
                    )
                    side_effect_state = correction_effect(task, attempt, sent is not None)
                    task.result_manifest = {
                        **task.result_manifest,
                        "side_effect_state": side_effect_state,
                    }
                if task.kind == "live_segment.asr":
                    side_effect_state = await recover_asr_effect(uow.session, task, attempt)
                    task.result_manifest = {
                        **task.result_manifest,
                        "side_effect_state": side_effect_state,
                    }
                if side_effect_state not in SAFE_SIDE_EFFECT_STATES:
                    # 尝试已经失去租约且外部调用可能已发出，原进程不会再写入终态。
                    # 在同一恢复事务中关闭仍在运行的模型记录，避免审计永久显示 RUNNING。
                    running_runs = (
                        await uow.session.scalars(
                            select(AgentRun)
                            .where(
                                AgentRun.task_attempt_id == attempt.id,
                                AgentRun.state == AgentRunState.RUNNING.value,
                            )
                            .with_for_update()
                        )
                    ).all()
                    for run in running_runs:
                        run.state = AgentRunState.UNKNOWN_EXTERNAL.value
                        run.finished_at = now
                attempt.state = AttemptState.LOST.value
                attempt.ended_at = now
                attempt.error = {
                    **(attempt.error or {}),
                    "code": "LEASE_EXPIRED",
                    "reason": "worker lease expired during recovery scan",
                }
                task.revision += 1
                task.updated_at = now

                if task.control == TaskControl.CANCEL_REQUESTED.value:
                    ensure_task_transition(task.state, TaskState.CANCELLED)
                    task.state = TaskState.CANCELLED.value
                    cancelled += 1
                    reason = "cancel_requested"
                elif task.control == TaskControl.PAUSE_REQUESTED.value:
                    ensure_task_transition(task.state, TaskState.WAITING_DEPENDENCY)
                    task.state = TaskState.WAITING_DEPENDENCY.value
                    task.control = TaskControl.PAUSED.value
                    task.control_reason = "user_paused"
                    paused += 1
                    reason = "user_paused"
                else:
                    if side_effect_state in SAFE_SIDE_EFFECT_STATES:
                        ensure_task_transition(task.state, TaskState.RETRY_WAITING)
                        task.state = TaskState.RETRY_WAITING.value
                        task.control_reason = "LEASE_EXPIRED_SAFE_RETRY"
                        task.available_at = now
                        safe_retries += 1
                        reason = "lease_expired_safe_retry"
                    else:
                        ensure_task_transition(task.state, TaskState.RETRY_WAITING)
                        task.state = TaskState.RETRY_WAITING.value
                        task.control_reason = UNKNOWN_SIDE_EFFECT_REASON
                        unknown_holds += 1
                        reason = UNKNOWN_SIDE_EFFECT_REASON
                    task.result_manifest = {
                        **task.result_manifest,
                        "recovery": {
                            "attempt_id": str(attempt.id),
                            "fence": attempt.fence,
                            "side_effect_state": side_effect_state,
                        },
                    }
                await uow.flush()
                await self._append_event(
                    uow.session,
                    task,
                    attempt.attempt_no,
                    EventTopic.TASK_UPDATED,
                    reason,
                )
                await uow.commit()
                recovered += 1
        return recovered, safe_retries, unknown_holds, cancelled, paused

    async def recover_lost_dispatches(self, *, limit: int = 100, live_only: bool = False) -> int:
        """仅补发已发布、逾期且本代从未认领的唤醒。不得重跑业务尝试。"""
        if not 1 <= limit <= 500:
            raise ValueError("派发恢复批量必须在 1 到 500 之间")
        candidates = await self._queued_dispatch_candidates(limit, live_only)
        recovered = 0
        for task_id, generation, _ in candidates:
            async with UnitOfWork(self.database.session_factory) as uow:
                task = await uow.session.scalar(
                    select(Task).where(Task.id == task_id).with_for_update(skip_locked=True)
                )
                if task is None or task.dispatch_generation != generation:
                    continue
                if not _safe_dispatch_manifest(task):
                    continue
                # 锁后另起语句，以新的 READ COMMITTED 快照复查队列、任务和全部尝试。
                # 预留经尝试关联到任务。首次派发没有旧尝试，无需扫描费用表。
                attempt_no = await self.runtime._latest_attempt_no(uow.session, task.id)
                if not await uow.session.scalar(
                    select(Task.id).where(
                        Task.id == task_id,
                        self._missing_dispatch(live_only),
                        *([~_has_provider_risk(task_id)] if attempt_no else []),
                    )
                ):
                    continue
                now = (await uow.session.execute(select(func.clock_timestamp()))).scalar_one()
                task.dispatch_generation += 1
                task.updated_at = now
                await task_and_outbox(
                    uow.session,
                    task=task,
                    topic="task.dispatch",
                    outbox_payload=self.runtime._dispatch_payload(task),
                )
                await self._append_event(
                    uow.session,
                    task,
                    attempt_no,
                    EventTopic.TASK_UPDATED,
                    "lost_dispatch_redispatched",
                )
                await uow.commit()
                recovered += 1
        # 锁竞争和待核费任务不能反复占满首页。末页后回到开头，异常保留原游标。
        if len(candidates) == limit:
            last_id, _, updated_at = candidates[-1]
            self._dispatch_after[live_only] = updated_at, last_id
        else:
            self._dispatch_after.pop(live_only, None)
        return recovered

    async def startup_recovery(self) -> RecoveryReport:
        (
            recovered,
            safe_retries,
            unknown_holds,
            cancelled,
            paused,
        ) = await self.recover_expired_leases()
        lost = await self.recover_lost_dispatches()
        dependencies = await self.runtime.release_waiting_tasks()
        return RecoveryReport(
            expired_leases=recovered,
            safe_retries=safe_retries,
            unknown_side_effect_holds=unknown_holds,
            attempts_cancelled=cancelled,
            attempts_paused=paused,
            lost_dispatches=lost,
            dependencies_released=dependencies,
        )

    async def _expired_attempt_candidates(
        self,
        limit: int,
        task_id: uuid.UUID | None = None,
        live_only: bool = False,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        async with UnitOfWork(self.database.session_factory) as uow:
            query = (
                select(Task.id, TaskAttempt.id)
                .join(TaskAttempt, TaskAttempt.task_id == Task.id)
                .where(
                    Task.state == TaskState.RUNNING.value,
                    TaskAttempt.state == AttemptState.RUNNING.value,
                    TaskAttempt.lease_expires_at.is_not(None),
                    TaskAttempt.lease_expires_at <= func.clock_timestamp(),
                    *([Task.id == task_id] if task_id else []),
                    Task.dispatch_generation == TaskAttempt.dispatch_generation,
                    *([Task.kind.in_(tuple(STAGES))] if live_only else []),
                )
                .order_by(TaskAttempt.lease_expires_at, Task.id)
                .limit(limit)
            )
            if task_id is None:
                # 批量选页先跳过被占用的行，随后立即提交。逐项执行时再避让，
                # 复查代次、状态和租约。按指定任务恢复保留原来的等待行为。
                query = query.with_for_update(skip_locked=True)
            rows = (await uow.session.execute(query)).all()
            await uow.commit()
            return [(task_id, attempt_id) for task_id, attempt_id in rows]

    def _missing_dispatch(self, live_only: bool) -> ColumnElement[bool]:
        key = cast(Task.id, Text) + ":" + cast(Task.dispatch_generation, Text)
        published = select(Outbox.id).where(
            Outbox.dedup_key == key,
            Outbox.topic == "task.dispatch",
            Outbox.published_at.is_not(None),
        )
        claimed = select(TaskAttempt.id).where(
            TaskAttempt.task_id == Task.id,
            or_(
                TaskAttempt.dispatch_generation == Task.dispatch_generation,
                TaskAttempt.state == AttemptState.RUNNING.value,
                TaskAttempt.error["side_effect_state"].astext.in_(
                    ("submitted", "unknown", "confirmed")
                ),
            ),
        )
        return and_(
            Task.state == TaskState.QUEUED.value,
            Task.control == TaskControl.NONE.value,
            Task.available_at <= func.statement_timestamp(),
            Task.updated_at
            <= func.statement_timestamp() - timedelta(seconds=self.dispatch_reconcile_seconds),
            *([Task.kind.in_(tuple(STAGES))] if live_only else []),
            published.exists(),
            ~claimed.exists(),
            ~self.gateway.live_dispatch_clause(
                stalled_seconds=max(3.0, self.runtime.limits.heartbeat_seconds * 3)
            ),
        )

    async def _queued_dispatch_candidates(
        self, limit: int, live_only: bool
    ) -> list[tuple[uuid.UUID, int, datetime]]:
        # 在 LIMIT 之前排除仍有队列保障的任务，避免大量健康任务遮住后面的丢派发。
        query = select(Task.id, Task.dispatch_generation, Task.updated_at).where(
            self._missing_dispatch(live_only)
        )
        if after := self._dispatch_after.get(live_only):
            query = query.where(tuple_(Task.updated_at, Task.id) > after)
        async with self.database.session() as db:
            rows = await db.execute(query.order_by(Task.updated_at, Task.id).limit(limit))
            return [(task_id, generation, updated_at) for task_id, generation, updated_at in rows]

    @staticmethod
    def _side_effect_state(task: Task, attempt: TaskAttempt) -> str:
        manifest_state = task.result_manifest.get("side_effect_state")
        if isinstance(manifest_state, str):
            return manifest_state
        error_state = (attempt.error or {}).get("side_effect_state")
        if isinstance(error_state, str):
            return error_state
        if bool(task.input_manifest.get("external_side_effects", False)):
            return "unknown"
        return "none"

    async def _append_event(
        self,
        session: object,
        task: Task,
        attempt_no: int,
        topic: EventTopic,
        reason: str,
    ) -> None:
        from sqlalchemy.ext.asyncio import AsyncSession

        if not isinstance(session, AsyncSession):
            raise TypeError("event append requires AsyncSession")
        payload = TaskPayload(
            task_id=task.id,
            state=TaskState(task.state),
            attempt_no=attempt_no,
            progress=None if task.progress is None else float(task.progress),
            reason=reason,
        )
        await self.events.append(
            session,
            topic=topic,
            object_id=task.id,
            payload=payload.model_dump(mode="json"),
        )


def _safe_dispatch_manifest(task: Task) -> bool:
    """旧代有未决或已确认的调用时，保留检查点，交由专用恢复流程核验。"""
    if TaskRuntime._unknown_effect(task):
        return False
    data = task.result_manifest
    for info in (data, data.get("failure"), data.get("recovery")):
        if isinstance(info, dict) and info.get("side_effect_state") not in (
            None,
            "none",
            "not_sent",
        ):
            return False
    workflows = data.get("workflows", {})
    return isinstance(workflows, dict) and all(
        isinstance(flow, dict) and not flow.get("inflight") for flow in workflows.values()
    )


def _has_provider_risk(task_id: uuid.UUID) -> ColumnElement[bool]:
    # 工具预留可能只关联 ToolCall。已有账本时不能单凭 released 覆盖收费证据。
    charged = (
        select(UsageReservation.id)
        .outerjoin(ToolCall, ToolCall.id == UsageReservation.tool_call_id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(
            or_(UsageReservation.agent_run_id == AgentRun.id, ToolCall.agent_run_id == AgentRun.id),
            or_(UsageReservation.state != "released", UsageLedger.id.is_not(None)),
        )
        .correlate(AgentRun)
    )
    return (
        select(AgentRun.id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            TaskAttempt.task_id == task_id,
            or_(
                AgentRun.state.in_(
                    (AgentRunState.RUNNING.value, AgentRunState.UNKNOWN_EXTERNAL.value)
                ),
                charged.exists(),
            ),
        )
        .exists()
    )


__all__ = ["RecoveryManager", "RecoveryReport"]


def correction_effect(task: Task, attempt: TaskAttempt, has_run: bool) -> str:
    """无调用证据与未决副作用分开。旧代过期后，提交外呼标记仍须通过 fence。"""
    if (
        has_run
        or TaskRuntime._unknown_effect(task)
        or task.result_manifest.get("side_effect_state") not in (None, "none", "not_sent")
        or (attempt.error or {}).get("side_effect_state") not in (None, "none", "not_sent")
    ):
        return "unknown"
    return "not_sent"
