"""短事务内串行判断 ASR 的多进程配额。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, Task, TaskAttempt
from finintel.runtime.config import RuntimeConfig
from finintel.runtime_settings import runtime_value


async def realtime_session_limit(db: AsyncSession, config: RuntimeConfig) -> int:
    return min(
        config.queues.queues["realtime_asr"].concurrency,
        await runtime_value(db, "asr_per_session", config.queues.limits.asr_per_session),
    )


async def asr_capacity(db: AsyncSession, task: Task, config: RuntimeConfig | None) -> bool:
    """调用者已锁定任务，并在同一事务中建立尝试。租约失效后自动释放配额。"""
    if config is None or task.content_id is None:
        return False
    # 单个直播会话独占 content_id。先取得事务锁，再用 READ COMMITTED 读取最新已提交尝试。
    await db.execute(select(func.pg_advisory_xact_lock(0x46494E, 0x415352)))
    total, local = (
        await db.execute(
            select(func.count(), func.count().filter(Task.content_id == task.content_id))
            .select_from(TaskAttempt)
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                Task.kind == "live_segment.asr",
                TaskAttempt.state == "RUNNING",
                TaskAttempt.lease_expires_at > func.clock_timestamp(),
            )
        )
    ).one()
    ended = await db.scalar(
        select(LiveSession.ended_at).where(LiveSession.content_id == task.content_id)
    )
    session_limit = (
        config.queues.queues["realtime_asr"].concurrency
        if ended is not None
        else await realtime_session_limit(db, config)
    )
    return total < config.queues.queues["realtime_asr"].concurrency and local < session_limit
