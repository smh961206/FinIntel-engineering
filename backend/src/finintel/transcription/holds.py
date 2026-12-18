"""只回收已有等价识别结果的终态任务保护，不操作媒体文件。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    MediaHold,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.runtime.service import TaskRuntime

from .persistence import Input


async def _stopped(db: AsyncSession, task: Task) -> bool:
    # 租约过期不能证明调用已停止。取消可能改变控制原因，检查所有尝试。
    unresolved = (
        select(TaskAttempt.id)
        .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .outerjoin(
            UsageLedger,
            (UsageLedger.reservation_id == UsageReservation.id)
            & UsageLedger.quality.in_(("reported", "reconciled")),
        )
        .where(
            TaskAttempt.task_id == task.id,
            or_(
                TaskAttempt.state.not_in(("SUCCEEDED", "FAILED", "CANCELLED")),
                TaskAttempt.ended_at.is_(None),
                AgentRun.state.in_(("RUNNING", "UNKNOWN_EXTERNAL")),
                AgentRun.id.is_not(None) & AgentRun.finished_at.is_(None),
                UsageReservation.state.not_in(("released", "settled")),
                (UsageReservation.state == "settled") & UsageLedger.id.is_(None),
            ),
        )
    )
    return not await db.scalar(
        select(unresolved.exists())
    ) and not await TaskRuntime.reconciliation_required(db, task)


async def _published(db: AsyncSession, task: Task, hold: MediaHold) -> bool:
    try:
        spec = Input.model_validate(task.input_manifest.get("semantic_inputs"))
    except ValueError:
        return False
    if spec.content_id != task.content_id or spec.artifact_id != hold.artifact_id:
        return False
    # 从原稿反查真正发布者。仅有相同文件哈希、已扣费或已有其他版本均不够。
    line = TranscriptSegment
    raw = DocumentVersion
    publication = (
        select(Task.id)
        .select_from(line)
        .join(Document, Document.id == line.raw_document_id)
        .join(raw, raw.id == Document.current_version_id)
        .join(SourceAnchor, SourceAnchor.source_version_id == raw.id)
        .join(AgentRun, AgentRun.id == raw.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(
            line.content_id == spec.content_id,
            line.artifact_id == spec.artifact_id,
            line.part_no == 1,
            line.sequence_no == spec.sequence_no,
            line.start_ms == spec.audio.start_ms,
            line.end_ms == spec.audio.end_ms,
            Document.kind == "raw_asr",
            Document.content_id == spec.content_id,
            raw.document_id == Document.id,
            raw.origin == "source",
            raw.input_hash == spec.audio.sha256,
            SourceAnchor.artifact_id == spec.artifact_id,
            SourceAnchor.start_ms == line.start_ms,
            SourceAnchor.end_ms == line.end_ms,
            SourceAnchor.quote_text == raw.body,
            AgentRun.state == "VALIDATED",
            AgentRun.model_snapshot["simulated"].as_boolean().is_(True),
            AgentRun.input_manifest == spec.model_dump(mode="json"),
            or_(
                TaskAttempt.state == "SUCCEEDED",
                and_(
                    TaskAttempt.state == "LOST",
                    Task.result_manifest["replayed"].as_boolean().is_(True),
                    Task.result_manifest["raw_version_id"].as_string() == cast(raw.id, String),
                    Task.result_manifest["ledger_id"].as_string() == cast(UsageLedger.id, String),
                ),
            ),
            Task.kind == "live_segment.asr",
            Task.content_id == spec.content_id,
            Task.state == "SUCCESS",
            UsageReservation.state == "settled",
            UsageLedger.quality.in_(("reported", "reconciled")),
        )
    )
    return bool(await db.scalar(select(publication.exists())))


async def release_terminal_holds(
    database: Database, *, after: UUID | None = None, limit: int = 32
) -> tuple[int, UUID | None]:
    """分页检查。返回本页释放数及下一页游标，末页后从头扫描。"""
    if not 1 <= limit <= 100:
        raise ValueError("保护核查批次大小无效")
    query = (
        select(MediaHold, Task)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaHold.reason == "asr",
            MediaHold.released_at.is_(None),
            Task.kind == "live_segment.asr",
            Task.state.in_(("SUCCESS", "FAILED", "CANCELLED")),
            Task.input_manifest["runtime_handler"].as_string() == "live_asr",
        )
        .order_by(MediaHold.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    if after is not None:
        query = query.where(MediaHold.id > after)
    released = 0
    async with database.session_factory.begin() as db:
        rows = (await db.execute(query)).all()
        for hold, task in rows:
            if await _stopped(db, task) and await _published(db, task, hold):
                hold.released_at = datetime.now(UTC)
                released += 1
        return released, rows[-1][0].id if len(rows) == limit else None
