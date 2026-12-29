"""直播重试从失败到再次投递均由任务后端处理，临时 PG17 回滚隔离。"""

import asyncio
import os
from pathlib import Path

import pytest
from live_fixture import create_live
from sqlalchemy import func, select, update

from finintel.db.models import Outbox, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_policy import STAGES
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import ClaimedAttempt, TaskDraft
from finintel.runtime.worker_catchup import SchedulerRuntime

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("kind", STAGES)
@pytest.mark.parametrize("effect", ["not_sent", "unknown"])
def test_live_retry_is_scheduled_without_user_input(kind: str, effect: str) -> None:
    async def check() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with database.engine.connect() as connection:
                await connection.begin()
                database.session_factory.configure(
                    bind=connection, join_transaction_mode="create_savepoint"
                )
                await _exercise(database, kind, effect)
                await connection.rollback()
        finally:
            await database.dispose()

    asyncio.run(check())


async def _exercise(database: Database, kind: str, effect: str) -> None:
    _, content, _ = await create_live(database)
    config = load_runtime_config(ROOT)
    scheduler = SchedulerRuntime(database, limits=config.queues.limits, config=config)
    task = (
        await scheduler.create_task(
            TaskDraft(
                kind=kind,
                content_id=content,
                queue="realtime_asr" if kind == "live_segment.asr" else "batch_analysis",
                workflow_key="live_retry_fixture",
                workflow_version="1",
                scope_key=str(content),
                node_id=kind,
                semantic_inputs={"fixture": str(content)},
                config_signature="fixture",
                external_side_effects=True,
            )
        )
    ).task
    claim = await scheduler.claim(task_id=task.id, dispatch_generation=1, worker_id="fixture")
    assert isinstance(claim, ClaimedAttempt)
    failed = await scheduler.fail_attempt(
        claim,
        code="TEMPORARY_ERROR",
        reason="离线模拟临时错误",
        retryable=True,
        side_effect_state=effect,
        retry_after_seconds=3600,
    )
    assert failed.task.state == "RETRY_WAITING"
    await scheduler.release_waiting_tasks()
    assert (await scheduler.get_task(task.id)).task.state == "RETRY_WAITING"

    # 只将本次合成任务的到期时间提前。重复扫描不能增加投递或重发未决请求。
    async with database.session_factory.begin() as db:
        await db.execute(
            update(Task).where(Task.id == task.id).values(available_at=func.clock_timestamp())
        )
    await scheduler.release_waiting_tasks()
    await scheduler.release_waiting_tasks()
    current = (await scheduler.get_task(task.id)).task
    expected = 2 if effect == "not_sent" else 1
    assert current.state == ("QUEUED" if effect == "not_sent" else "RETRY_WAITING")
    assert current.dispatch_generation == expected
    async with database.session() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(Outbox)
                .where(
                    Outbox.topic == "task.dispatch",
                    Outbox.payload["task_id"].astext == str(task.id),
                )
            )
            == expected
        )
        assert await db.scalar(select(Task.id).where(Task.rerun_of_task_id == task.id)) is None
