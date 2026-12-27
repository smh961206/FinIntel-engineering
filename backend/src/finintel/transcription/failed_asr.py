"""未外发失败 ASR 的受控重试与删除前放弃。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    Task,
    TaskAttempt,
    UsageReservation,
)
from finintel.runtime.errors import RerunNotAllowed
from finintel.runtime.states import JoinPolicy

if TYPE_CHECKING:
    from finintel.runtime.service import TaskRuntime, TaskView


FAILED_ASR_DELETE_BLOCKER = (
    "本场有失败且未生成逐字稿的转写，请重试转写，或确认放弃未转写部分后删除。"
)


@dataclass(frozen=True, slots=True)
class FailedAsrHold:
    hold: MediaHold
    artifact: MediaArtifact
    task: Task


def _failure(task: Task) -> dict[str, Any]:
    result = task.result_manifest or {}
    failure = result.get("failure") if isinstance(result, dict) else None
    return failure if isinstance(failure, dict) else {}


async def _eligible_holds(
    db: AsyncSession, live: LiveSession, *, lock: bool = False, source_id: UUID | None = None
) -> list[FailedAsrHold]:
    statement = (
        select(MediaHold, MediaArtifact, MediaBlob, Task)
        .join(MediaArtifact, MediaArtifact.id == MediaHold.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaArtifact.content_id == live.content_id,
            MediaArtifact.released_at.is_(None),
            MediaHold.reason == "asr",
            MediaHold.released_at.is_(None),
            Task.content_id == live.content_id,
            Task.kind == "live_segment.asr",
            Task.state == "FAILED",
            Task.control == "none",
        )
        .order_by(MediaHold.id)
    )
    if source_id is not None:
        statement = statement.where(Task.id == source_id)
    if lock:
        statement = statement.with_for_update(of=MediaHold)
    rows = [
        (hold, artifact, blob, task)
        for hold, artifact, blob, task in (await db.execute(statement)).all()
        if blob.state == "ready"
        and blob.deleted_at is None
        and _failure(task).get("side_effect_state") == "not_sent"
    ]
    if not rows:
        return []

    task_ids = [task.id for _, _, _, task in rows]
    attempts = (
        await db.execute(
            select(
                TaskAttempt.task_id,
                TaskAttempt.state,
                TaskAttempt.ended_at,
                TaskAttempt.error["side_effect_state"].astext,
            ).where(TaskAttempt.task_id.in_(task_ids))
        )
    ).all()
    by_task: dict[UUID, list[bool]] = defaultdict(list)
    for task_id, state, ended_at, effect in attempts:
        by_task[task_id].append(
            state == "FAILED" and ended_at is not None and effect in (None, "none", "not_sent")
        )

    external = set(
        await db.scalars(
            select(TaskAttempt.task_id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .where(TaskAttempt.task_id.in_(task_ids))
            .distinct()
        )
    )
    reserved = set(
        await db.scalars(
            select(TaskAttempt.task_id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .where(TaskAttempt.task_id.in_(task_ids))
            .distinct()
        )
    )
    eligible: list[FailedAsrHold] = []
    for hold, artifact, _, task in rows:
        task_attempts = by_task.get(task.id, [])
        if (
            task_attempts
            and all(task_attempts)
            and task.id not in external
            and task.id not in reserved
        ):
            eligible.append(FailedAsrHold(hold=hold, artifact=artifact, task=task))
    return eligible


async def failed_asr_abandonable_for_delete(db: AsyncSession, live: LiveSession) -> int:
    """只有全部活动保护均可放弃时才返回数量，供删除确认展示。"""
    from finintel.live_media_cleanup import _recording_rows

    recording = await _recording_rows(db, live)
    artifact_ids = [artifact.id for artifact, _ in recording if artifact.released_at is None]
    if not artifact_ids:
        return 0
    active_holds = set(
        await db.scalars(
            select(MediaHold.id).where(
                MediaHold.artifact_id.in_(artifact_ids), MediaHold.released_at.is_(None)
            )
        )
    )
    if not active_holds:
        return 0
    eligible = await _eligible_holds(db, live)
    if {row.hold.id for row in eligible} != active_holds:
        return 0
    return len(eligible)


async def abandon_failed_asr_holds(db: AsyncSession, live: LiveSession) -> list[UUID]:
    """在当前删除事务中释放符合严格条件的失败保护，其他阻碍由调用方继续检查。"""
    rows = await _eligible_holds(db, live, lock=True)
    if not rows:
        return []
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    for row in rows:
        row.hold.released_at = now
    task_ids = sorted(row.task.id for row in rows)
    db.add(
        AuditLog(
            actor="local",
            operation="live.failed_asr_abandoned",
            object_id=live.id,
            changes={
                "reason": "delete_confirmed",
                "task_ids": [str(task_id) for task_id in task_ids],
                "hold_ids": sorted(str(row.hold.id) for row in rows),
            },
        )
    )
    await db.flush()
    return task_ids


def _retry_draft(source: Task, request_key: str) -> Any:
    from finintel.runtime.service import TaskDraft

    manifest = source.input_manifest if isinstance(source.input_manifest, dict) else {}
    spec = manifest.get("semantic_inputs")
    handler = manifest.get("runtime_handler")
    queue = manifest.get("runtime_queue")
    config_signature = manifest.get("config_signature")
    scope_key = manifest.get("scope_key")
    node_id = manifest.get("node_id")
    if (
        handler != "live_asr"
        or not isinstance(spec, dict)
        or not isinstance(queue, str)
        or not isinstance(config_signature, str)
        or not isinstance(scope_key, str)
        or not isinstance(node_id, str)
    ):
        raise RerunNotAllowed("失败任务缺少可复用的冻结转写配置。")
    artifact_id = spec.get("artifact_id")
    try:
        parsed_artifact = UUID(str(artifact_id))
    except (TypeError, ValueError) as exc:
        raise RerunNotAllowed("失败任务缺少可复用的音频引用。") from exc
    return TaskDraft(
        kind="live_segment.asr",
        queue=queue,
        workflow_key=source.workflow_key or "live_segment",
        workflow_version=source.workflow_version or "1",
        scope_key=scope_key,
        node_id=node_id,
        semantic_inputs=dict(spec),
        config_signature=config_signature,
        input_manifest={
            "failed_asr_retry": {
                "source_task_id": str(source.id),
                "request_key": request_key.strip()[:128],
                "source_failure": _failure(source),
            }
        },
        priority=source.priority,
        content_id=source.content_id,
        rerun_generation=source.id.int,
        external_side_effects=True,
        handler="live_asr",
        hold_artifact_id=parsed_artifact,
    )


async def verified_retry_sources(
    db: AsyncSession, task: Task, session_id: UUID, artifact_id: UUID
) -> set[UUID]:
    """只排除由 retry_failed_asr 建立且仍能证明未外发的同片祖先。"""
    from .checkpoint import KEY

    if "failed_asr_retry" not in task.input_manifest and (
        task.rerun_of_task_id is None or task.input_manifest.get("manual_live")
    ):
        return set()
    live = await db.get(LiveSession, session_id)
    if live is None or live.content_id != task.content_id:
        raise ValueError("重试场次归属不符")
    child = task
    verified: set[UUID] = set()
    while child.rerun_of_task_id is not None or "failed_asr_retry" in child.input_manifest:
        source_id = child.rerun_of_task_id
        marker = child.input_manifest.get("failed_asr_retry")
        if (
            not source_id
            or source_id == task.id
            or source_id in verified
            or not isinstance(marker, dict)
            or marker.get("source_task_id") != str(source_id)
            or not isinstance(marker.get("request_key"), str)
            or not marker["request_key"].strip()
        ):
            raise ValueError("重试来源标记缺失或归属不符")
        matches = [
            row.task
            for row in await _eligible_holds(db, live, lock=True, source_id=source_id)
            if row.task.id == source_id and row.hold.artifact_id == artifact_id
        ]
        if len(matches) != 1:
            raise ValueError("无法确认原任务未外发或仍持有同一音频")
        source = matches[0]
        expected = _retry_draft(source, marker["request_key"])
        if (
            child.kind != expected.kind
            or child.content_id != source.content_id
            or child.input_manifest != expected.manifest()
            or child.idempotency_key != expected.idempotency_key()
            or source.input_manifest.get("manual_live")
            or source.result_manifest.get("side_effect_state") not in (None, "none", "not_sent")
            or KEY in source.result_manifest
        ):
            raise ValueError("重试任务与原任务冻结输入不匹配")
        verified.add(source_id)
        child = source
    return verified


async def retry_failed_asr(runtime: TaskRuntime, task_id: UUID, request_key: str) -> TaskView:
    """为一个已证实未外发的失败 ASR 创建关联替代任务。"""
    if not request_key.strip():
        raise RerunNotAllowed("重试请求缺少幂等标识。")

    class ExistingRetry(Exception):
        def __init__(self, identifier: UUID) -> None:
            self.identifier = identifier

    async with runtime.database.session() as db:
        source = await db.get(Task, task_id)
        if source is None or source.kind != "live_segment.asr" or source.state != "FAILED":
            raise RerunNotAllowed("只有失败并已终止的直播转写可以重试。")
        existing = await db.scalar(
            select(Task.id)
            .where(Task.rerun_of_task_id == source.id, Task.kind == "live_segment.asr")
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(1)
        )
        if existing is not None:
            return await runtime.get_task(existing)
        live = await db.scalar(
            select(LiveSession).where(LiveSession.content_id == source.content_id)
        )
        if live is None or source.id not in {
            row.task.id for row in await _eligible_holds(db, live)
        }:
            raise RerunNotAllowed("该失败任务没有满足重试条件的未外发音频保护。")
        draft = _retry_draft(source, request_key)

    async def guard(db: AsyncSession) -> None:
        locked = await db.scalar(select(Task).where(Task.id == task_id).with_for_update())
        if locked is None or locked.state != "FAILED":
            raise RerunNotAllowed("失败任务状态已经变化。")
        existing = await db.scalar(
            select(Task.id)
            .where(Task.rerun_of_task_id == task_id, Task.kind == "live_segment.asr")
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(1)
        )
        if existing is not None:
            raise ExistingRetry(existing)
        live = await db.scalar(
            select(LiveSession).where(LiveSession.content_id == locked.content_id)
        )
        if live is None or task_id not in {row.task.id for row in await _eligible_holds(db, live)}:
            raise RerunNotAllowed("失败任务或音频保护已变化，请刷新后核对。")

    try:
        return await runtime._create_task_transaction(
            draft,
            dependency_ids=(),
            join_policy=JoinPolicy.SUCCESS,
            rerun_of_task_id=task_id,
            guard=guard,
        )
    except ExistingRetry as exc:
        return await runtime.get_task(exc.identifier)
    except IntegrityError as exc:
        async with runtime.database.session() as db:
            existing = await db.scalar(
                select(Task.id)
                .where(Task.rerun_of_task_id == task_id, Task.kind == "live_segment.asr")
                .order_by(Task.created_at.desc(), Task.id.desc())
                .limit(1)
            )
            if existing is not None:
                return await runtime.get_task(existing)
        raise RerunNotAllowed("该重试请求已受理，请在任务中心查看。") from exc


__all__ = [
    "FAILED_ASR_DELETE_BLOCKER",
    "abandon_failed_asr_holds",
    "failed_asr_abandonable_for_delete",
    "retry_failed_asr",
]
