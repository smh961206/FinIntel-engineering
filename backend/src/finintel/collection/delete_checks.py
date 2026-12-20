"""博主归档与单账号解绑的只读预检，写入时在博主锁内重查。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Content,
    LiveSession,
    PlatformAccount,
    Publication,
    RecordingLease,
    RecordingRun,
    Task,
    TaskAttempt,
)
from finintel.history import has_unsettled_usage, task_tree
from finintel.runtime.service import UNKNOWN_SIDE_EFFECT_REASON, TaskRuntime
from finintel.runtime.states import TASK_TERMINAL_STATES


async def delete_blocker(
    db: AsyncSession, creator_id: UUID, account_id: UUID | None = None
) -> str | None:
    sessions = select(LiveSession.id).where(LiveSession.creator_id == creator_id)
    accounts = select(cast(PlatformAccount.id, Text)).where(
        PlatformAccount.creator_id == creator_id
    )
    contents = select(Content.id).where(Content.creator_id == creator_id)
    if account_id is not None:
        sessions = sessions.where(LiveSession.account_id == account_id)
        accounts = accounts.where(PlatformAccount.id == account_id)
        contents = contents.where(
            or_(
                Content.id.in_(
                    select(LiveSession.content_id).where(LiveSession.account_id == account_id)
                ),
                Content.id.in_(
                    select(Publication.content_id).where(Publication.account_id == account_id)
                ),
            )
        )

    # 离线、已中断的场次也可能仍在封存，不能仅检查当前监控状态。
    recording = await db.scalar(
        select(RecordingRun.state)
        .where(
            RecordingRun.session_id.in_(sessions),
            or_(
                RecordingRun.ended_at.is_(None),
                RecordingRun.process_info["deferred_archive"].astext.is_not(None),
            ),
        )
        .limit(1)
    )
    if recording is not None:
        if recording == "STOPPING":
            return "录制正在封存，请等待封存完成。"
        return "请先在直播详情停止录制，等待封存完成后再删除。"
    if await db.scalar(
        select(RecordingLease.id)
        .where(
            RecordingLease.session_id.in_(sessions),
            RecordingLease.expires_at > func.clock_timestamp(),
        )
        .limit(1)
    ):
        return "录制租约仍有效，请等待录制进程释放租约。"

    scope = or_(
        Task.content_id.in_(contents),
        Task.input_manifest["account_id"].as_string().in_(accounts),
        Task.input_manifest["session_id"]
        .as_string()
        .in_(select(cast(LiveSession.id, Text)).where(LiveSession.id.in_(sessions))),
    )
    if account_id is None:
        scope = or_(scope, Task.input_manifest["creator_id"].as_string() == str(creator_id))
    tree = task_tree(select(Task.id).where(scope))
    ids = select(tree.c.id)
    state = await db.scalar(
        select(Task.state).where(Task.id.in_(ids), Task.state.not_in(TASK_TERMINAL_STATES)).limit(1)
    )
    if state == "RETRY_WAITING":
        return "关联任务正在等待重试，请到任务中心查看。"
    if state or await db.scalar(
        select(TaskAttempt.id)
        .where(TaskAttempt.task_id.in_(ids), TaskAttempt.state == "RUNNING")
        .limit(1)
    ):
        return "关联任务或下游处理尚未结束，请到任务中心查看。"

    unpaid = "关联任务费用尚未结清，请等待预留释放或完成对账。"
    if await has_unsettled_usage(db, ids):
        return unpaid
    # 仅核实存在未知外部效果的任务，不逐个读取全部历史任务的账本。
    manifest = Task.result_manifest
    candidates = await db.scalars(
        select(Task).where(
            Task.id.in_(ids),
            or_(
                Task.control_reason == UNKNOWN_SIDE_EFFECT_REASON,
                *(
                    info["side_effect_state"].as_string().in_(("submitted", "unknown"))
                    for info in (manifest, manifest["failure"], manifest["recovery"])
                ),
            ),
        )
    )
    for task in candidates:
        if await TaskRuntime.reconciliation_required(db, task):
            return unpaid
    return None


async def require_deletable(
    db: AsyncSession, creator_id: UUID, account_id: UUID | None = None
) -> None:
    if reason := await delete_blocker(db, creator_id, account_id):
        raise HTTPException(409, reason)
