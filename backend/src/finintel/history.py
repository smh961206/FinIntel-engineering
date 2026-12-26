"""工作台历史可见性，原业务对象和关联证据始终保留。"""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import DateTime, Select, Text, cast, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE

from finintel.db.models import (
    AgentRun,
    AuditLog,
    LiveSession,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
    Setting,
    Task,
    TaskAttempt,
    TaskDependency,
    ToolCall,
    UsageReservation,
)
from finintel.db.notifications import notify_media_cleanup
from finintel.db.session import Database
from finintel.live_media_cleanup import (
    LiveMediaCleanupBlocked,
    LiveMediaCleanupPlan,
    prepare_live_media_cleanup,
    recording_media_delete_blocker,
)
from finintel.recording.retirement import DIRECTORIES, LIVE_DELETE_PREFIX
from finintel.runtime.states import TASK_TERMINAL_STATES, is_terminal_task_state
from finintel.transcription.failed_asr import (
    FAILED_ASR_DELETE_BLOCKER,
    abandon_failed_asr_holds,
    failed_asr_abandonable_for_delete,
)

type Kind = Literal["task", "live"]


def _prefix(kind: Kind) -> str:
    return LIVE_DELETE_PREFIX if kind == "live" else "history.deleted.task."


def visible(kind: Kind, identifier: InstrumentedAttribute[UUID]) -> ColumnElement[bool]:
    key = literal(_prefix(kind)) + cast(identifier, Text)
    marker = select(Setting.id).where(Setting.key == key)
    if kind == "live":
        # 中断场次可被接回。只隐藏同一次中断，不影响旧版永久删除标记。
        stamp = Setting.value["interrupted_at"].astext
        marker = marker.where(
            stamp.is_(None)
            | (
                (LiveSession.state == "INTERRUPTED")
                & (LiveSession.ended_at == cast(stamp, DateTime(timezone=True)))
            )
        )
    return ~marker.exists()


def task_tree(roots: Select[UUID]) -> CTE:
    # 依赖与重跑都可能跨多级。UNION 去重，避免重复路径或环导致无限递归。
    edges = union_all(
        select(TaskDependency.depends_on_id.label("parent"), TaskDependency.task_id.label("child")),
        select(Task.rerun_of_task_id, Task.id).where(Task.rerun_of_task_id.is_not(None)),
    ).subquery()
    children = roots.cte(recursive=True)
    return children.union(select(edges.c.child).join(children, edges.c.parent == children.c.id))


async def has_unsettled_usage(db: AsyncSession, tasks: Select[UUID]) -> bool:
    runs = (
        select(AgentRun.id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(TaskAttempt.task_id.in_(tasks))
    )
    calls = select(ToolCall.id).where(ToolCall.agent_run_id.in_(runs))
    unsettled = select(UsageReservation.id).where(
        (UsageReservation.agent_run_id.in_(runs) | UsageReservation.tool_call_id.in_(calls)),
        UsageReservation.state.in_(("reserved", "submitted", "unknown")),
    )
    return bool(await db.scalar(select(unsettled.exists())))


async def task_delete_blocker(db: AsyncSession, task: Task) -> str | None:
    # 复用重试前的对账判定，包括费用未知且尚无对账凭证的情况。
    from finintel.runtime.service import TaskRuntime

    if not is_terminal_task_state(task.state):
        return "任务尚未结束，请等待任务结束后再删除。"
    if await db.scalar(
        select(TaskAttempt.id)
        .where(TaskAttempt.task_id == task.id, TaskAttempt.state == "RUNNING")
        .limit(1)
    ):
        return "仍有执行中的任务尝试，请等待执行结束。"

    children = task_tree(select(Task.id).where(Task.id == task.id))
    pending = await db.scalar(
        select(Task.state)
        .join(children, Task.id == children.c.id)
        .where(Task.state.not_in(TASK_TERMINAL_STATES))
        .limit(1)
    )
    if pending:
        if pending == "RETRY_WAITING":
            return "关联任务正在等待重试，请等待重试结束或取消该任务。"
        return "下游任务或重跑任务尚未结束，请稍后再试。"

    if await has_unsettled_usage(
        db, select(Task.id).where(Task.id == task.id)
    ) or await TaskRuntime.reconciliation_required(db, task):
        return "任务费用尚未结清，请等待预留释放或完成对账。"
    return None


async def live_delete_blocker(
    db: AsyncSession, session_id: UUID, content_id: UUID, state: str
) -> str | None:
    if state not in ("CLOSED", "INTERRUPTED"):
        return "本场直播尚未结束，请在直播结束后再删除。"
    if await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session_id,
            or_(
                RecordingRun.ended_at.is_(None),
                RecordingRun.state.in_(("STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPING")),
                RecordingRun.process_info["deferred_archive"].astext.is_not(None),
            ),
        )
        .limit(1)
    ):
        return "本场仍在录制、重连或封存，请等待录制结束。"
    if await db.scalar(
        select(RecordingLease.id).where(
            RecordingLease.session_id == session_id,
            RecordingLease.expires_at > func.clock_timestamp(),
        )
    ):
        return "录制租约仍有效，请等待录制进程释放租约。"
    if await db.scalar(
        select(Task.id)
        .where(Task.content_id == content_id, Task.state.not_in(TASK_TERMINAL_STATES))
        .limit(1)
    ):
        return "本场还有未结束的转写、分析或媒体处理等任务，请到任务中心查看。"
    live = await db.get(LiveSession, session_id)
    if live is None:
        return None
    if reason := await recording_media_delete_blocker(db, live):
        if reason == "本场录像仍被播放、转写或导出使用，请稍后再删除。" and (
            await failed_asr_abandonable_for_delete(db, live)
        ):
            return FAILED_ASR_DELETE_BLOCKER
        return reason
    return None


async def delete_record(
    database: Database,
    kind: Kind,
    identifier: UUID,
    match: str,
    *,
    abandon_failed_asr: bool = False,
) -> None:
    key = _prefix(kind) + str(identifier)
    async with database.session() as db, db.begin():
        if kind == "task":
            task = await db.get(Task, identifier, with_for_update=True)
            if task is None:
                raise HTTPException(404, "任务不存在")
            revision = task.revision
            record: Task | LiveSession = task
        else:
            live = await db.get(LiveSession, identifier, with_for_update=True)
            if live is None:
                raise HTTPException(404, "直播不存在")
            version = await db.get(
                ResourceRevision, ("live_session", str(identifier)), with_for_update=True
            )
            revision = version.revision if version else 0
            record = live
        marker = await db.scalar(select(Setting).where(Setting.key == key))
        if marker is not None and (
            kind == "task"
            or not await db.scalar(
                select(LiveSession.id).where(
                    LiveSession.id == identifier, visible("live", LiveSession.id)
                )
            )
        ):
            return
        if match != f'"{kind}-revision-{revision}"':
            raise HTTPException(412, "记录已变化，请重新查看后确认")
        abandoned: list[UUID] = []
        if isinstance(record, LiveSession) and abandon_failed_asr:
            abandoned = await abandon_failed_asr_holds(db, record)
        blocker = (
            await task_delete_blocker(db, record)
            if isinstance(record, Task)
            else await live_delete_blocker(db, record.id, record.content_id, record.state)
        )
        if blocker:
            raise HTTPException(409, blocker)
        value: dict[str, str | int | list[str]] = {"revision": revision}
        media_plan: LiveMediaCleanupPlan | None = None
        if isinstance(record, LiveSession) and record.state == "INTERRUPTED":
            if record.ended_at is None:
                raise HTTPException(409, "缺少停止跟踪时间，请核查场次状态。")
            value["interrupted_at"] = record.ended_at.isoformat()
        if isinstance(record, LiveSession):
            value["delete_recording_files"] = True
            try:
                media_plan = await prepare_live_media_cleanup(db, record)
            except LiveMediaCleanupBlocked as error:
                raise HTTPException(409, str(error)) from error
            value[DIRECTORIES] = list(media_plan.run_directories) if media_plan is not None else []
        if marker is None:
            db.add(Setting(key=key, value=value))
        else:
            marker.value = value
            marker.updated_at = func.clock_timestamp()
        if media_plan is not None:
            await notify_media_cleanup(db)
        db.add(
            AuditLog(
                actor="local",
                operation=f"delete_{kind}_record",
                object_id=identifier,
                changes={
                    "revision": revision,
                    **({"media_blob_count": len(media_plan.deleting_blobs)} if media_plan else {}),
                    **({"failed_asr_abandoned": len(abandoned)} if abandoned else {}),
                },
            )
        )
