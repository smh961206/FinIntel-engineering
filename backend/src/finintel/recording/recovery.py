"""仅扫描合成录制已提交的批次。已存在业务任务时由任务运行时决定是否重试。"""

import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import MediaHold, MediaSegment, RecordingRun, Task
from finintel.runtime.service import TaskRuntime

from .dispatch import dispatch_audio, dispatchable

logger = logging.getLogger(__name__)


async def recover_page(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    *,
    after: UUID | None = None,
    limit: int = 8,
) -> UUID | None:
    """每轮只看有限个缺任务的 run。翻页绕过持续损坏的清单，不按文件名猜测进度。"""
    if not 1 <= limit <= 100:
        raise ValueError("恢复批次大小无效")
    registered = (
        select(func.count(func.distinct(MediaSegment.sequence_no)))
        .join(MediaHold, MediaHold.artifact_id == MediaSegment.artifact_id)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaSegment.run_id == RecordingRun.id,
            MediaSegment.track == "audio",
            MediaHold.reason == "asr",
            Task.kind == "live_segment.asr",
        )
        .correlate(RecordingRun)
        .scalar_subquery()
    )
    info = RecordingRun.process_info
    query = (
        select(RecordingRun.id)
        .where(
            dispatchable(),
            info["audio_batches"].as_integer() > registered,
        )
        .order_by(RecordingRun.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(RecordingRun.id > after)
    async with runtime.database.session() as db:
        pending = (await db.scalars(query)).all()
    for run_id in pending:
        try:
            await dispatch_audio(runtime, providers, root, run_id, missing_only=True)
        except Exception as exc:
            # 保留故障媒体，避免把文件路径、清单内容或数据库参数写进日志。
            logger.warning("音频补投失败 run=%s error=%s", run_id, type(exc).__name__)
    return pending[-1] if len(pending) == limit else None
