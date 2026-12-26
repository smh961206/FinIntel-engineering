"""扫描已授权录制的提交批次。既有任务由运行时管理。"""

import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import and_, func, or_, select

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import MediaHold, MediaSegment, RecordingRun, Task
from finintel.pipeline_observation import audio_dispatch_failed
from finintel.runtime.service import TaskRuntime

from .audio_status import audio_dispatch_confirmed, confirmed_audio_clause
from .dispatch import dispatch_audio
from .retirement import dispatchable

logger = logging.getLogger(__name__)


async def recover_page(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    *,
    after: UUID | None = None,
    limit: int = 8,
    real_sessions: tuple[UUID, ...] = (),
    completed_manifests: dict[UUID, str] | None = None,
) -> UUID | None:
    """每轮只看有限个缺任务或待复核终场清单的 run。翻页绕过持续损坏的清单。"""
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
        select(
            RecordingRun.id,
            info["manifest_sha256"].astext,
            or_(RecordingRun.ended_at.is_(None), confirmed_audio_clause()),
        )
        .where(
            dispatchable(real_sessions),
            info["audio_batches"].as_integer() > 0,
            or_(
                RecordingRun.ended_at.is_not(None),
                ~confirmed_audio_clause(),
                registered < info["audio_batches"].as_integer(),
            )
            if real_sessions
            else or_(
                info["audio_batches"].as_integer() > registered,
                # 合成流可能已在录制中投完全部批次，仍需核验最终清单。
                and_(
                    RecordingRun.ended_at.is_not(None),
                    ~confirmed_audio_clause(),
                ),
            ),
        )
        .order_by(RecordingRun.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(RecordingRun.id > after)
    async with runtime.database.session() as db:
        pending = (await db.execute(query)).all()
    for run_id, digest, confirmed in pending:
        # 只在本次事务内清单、关场状态及确认标记一致时复用，省去逐条重新开会话。
        if (
            confirmed
            and digest
            and completed_manifests is not None
            and completed_manifests.get(run_id) == digest
        ):
            continue
        try:
            await dispatch_audio(
                runtime, providers, root, run_id, missing_only=True, real_sessions=real_sessions
            )
            if completed_manifests is not None and digest:
                async with runtime.database.session() as db:
                    run = await db.get(RecordingRun, run_id)
                    if run and (run.ended_at is None or audio_dispatch_confirmed(run.process_info)):
                        completed_manifests[run_id] = digest
        except Exception as exc:
            # 保留故障媒体，避免把文件路径、清单内容或数据库参数写进日志。
            audio_dispatch_failed(run_id, digest, exc)
            logger.warning("音频补投失败 run=%s error=%s", run_id, type(exc).__name__)
    return pending[-1][0] if len(pending) == limit else None
