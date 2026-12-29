"""离线下播扫描。候选只用于唤醒，真实发布权限由快照和业务任务复核。"""

import logging
from uuid import UUID

from sqlalchemy import or_, select

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    RecordingRun,
    Report,
    Task,
    TranscriptSegment,
)
from finintel.recording.retirement import session_processing_blocked
from finintel.runtime.service import TaskRuntime
from finintel.runtime.states import TASK_TERMINAL_STATES, TaskState

from .closeout import pending_archive, pending_audio, pending_text
from .partial_report import KIND, enqueue_partial_report

logger = logging.getLogger(__name__)


async def schedule_page(
    runtime: TaskRuntime, *, after: UUID | None = None, limit: int = 8
) -> UUID | None:
    """按场次翻页。到末页后由下一轮从头检查迟到稿件及新增缺口。"""
    if not 1 <= limit <= 100:
        raise ValueError("下播扫描批次大小无效")
    runs = select(RecordingRun.id).where(RecordingRun.session_id == LiveSession.id)
    non_synthetic = runs.where(
        RecordingRun.process_info["synthetic"].as_string().is_distinct_from("true")
    )
    # 等待预算、重试、暂停时仍由原业务任务控制，不能用新摘要绕过等待。
    busy = select(Task.id).where(
        Task.content_id == LiveSession.content_id,
        Task.kind == KIND,
        or_(Task.state.not_in(TASK_TERMINAL_STATES), Task.state == TaskState.CANCELLED),
    )
    manual = (
        select(Report.id)
        .join(Document, Document.id == Report.document_id)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(
            Report.content_id == LiveSession.content_id,
            Report.kind == "live_partial",
            DocumentVersion.origin == "human",
        )
    )
    query = (
        select(LiveSession.id)
        .where(
            LiveSession.state.in_(("FINALIZING", "CLOSED")),
            LiveSession.platform_state == "OFFLINE",
            LiveSession.ended_at.is_not(None),
            ~session_processing_blocked(),
            runs.exists(),
            ~non_synthetic.exists(),
            ~pending_archive(LiveSession.id).exists(),
            ~pending_audio(LiveSession.id).exists(),
            ~pending_text(LiveSession.content_id, wait_layout=True).exists(),
            ~busy.exists(),
            ~manual.exists(),
            select(TranscriptSegment.id)
            .where(TranscriptSegment.content_id == LiveSession.content_id)
            .exists(),
        )
        .order_by(LiveSession.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(LiveSession.id > after)
    async with runtime.database.session() as db:
        page = (await db.scalars(query)).all()
    for session_id in page:
        try:
            await enqueue_partial_report(runtime, session_id)
        except Exception as exc:
            # 不让单场异常饿死其他场次。正文、SQL 和错误参数不得写入日志。
            logger.warning("下播报告待复核 session=%s error=%s", session_id, type(exc).__name__)
    return page[-1] if len(page) == limit else None
