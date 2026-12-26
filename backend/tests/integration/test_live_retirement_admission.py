"""用临时 PG17 验证直播删除与后台调度在同一个场次上的边界。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.prompt_review import REAL_KINDS, REVIEW_KIND, source_task
from finintel.config.models import ASRNextLive, CorrectionPilot
from finintel.db.models import (
    AgentRun,
    Content,
    LiveSession,
    Outbox,
    RecordingRun,
    Setting,
    Task,
    TaskAttempt,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_policy import (
    LIVE_TASK_KINDS,
    STAGES,
    Admission,
    authorized_session,
    check_creator_access,
    eligible_page,
    enable_standard_processing,
)
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.timeline.persistence import active_session_content
from finintel.transcription.pilot import resolve_next_live
from finintel.transcription.real_correction import _session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
ROOT = Path(__file__).resolve().parents[3]


def _run(sid: UUID, number: int) -> RecordingRun:
    now = datetime.now(UTC)
    return RecordingRun(
        id=uuid4(),
        session_id=sid,
        run_no=number,
        fence=number,
        state="STOPPED",
        started_at=now,
        ended_at=now,
    )


async def _correction_sample(db: AsyncSession, content_id: UUID) -> UUID:
    task = Task(
        kind="live_segment.correct",
        content_id=content_id,
        state="SUCCESS",
        idempotency_key=str(uuid4()),
    )
    db.add(task)
    await db.flush()
    attempt = TaskAttempt(
        task_id=task.id, dispatch_generation=0, attempt_no=1, fence=1, state="SUCCEEDED"
    )
    db.add(attempt)
    await db.flush()
    run = AgentRun(
        task_attempt_id=attempt.id,
        agent_kind="PT-025",
        model_snapshot={},
        input_manifest={},
        state="VALIDATED",
    )
    db.add(run)
    await db.flush()
    return run.id


async def _check_access(db: AsyncSession, live: LiveSession, *, allowed: bool) -> None:
    # 只观察本场在游标后的首个位置，不依赖其他用例是否已创建历史场次。
    after = UUID(int=live.id.int - 1)
    for kind, stage in STAGES.items():
        page, _ = await eligible_page(db, stage, after)
        assert (live.id in page) is allowed
        selected = await authorized_session(db, live.content_id, stage)
        assert selected == (live.id if allowed else None)
        access = await check_creator_access(db, live.content_id, kind)
        assert isinstance(access, Admission) is allowed
    content = await db.scalar(active_session_content(live.id))
    assert content == (live.content_id if allowed else None)
    pilot = CorrectionPilot(session_id=live.id, limit_cny=Decimal(1), max_calls=1)
    assert (await _session(db, pilot) is not None) is allowed


def test_retired_live_is_excluded_before_paging_and_does_not_transfer_next_live_grant() -> None:
    asyncio.run(_check_stages())


async def _check_stages() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        async with database.session() as db:
            await enable_standard_processing(db)
            live = await db.get(LiveSession, sid)
            assert live is not None
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = datetime.now(UTC)
            marker = Setting(key=f"history.deleted.live.{sid}", value={"hidden": True})
            old = _run(sid, 1)
            db.add_all([marker, old])
            await db.flush()
            sample = await _correction_sample(db, live.content_id)
            await source_task(db, sample, "PT-025")
            await _check_access(db, live, allowed=True)

            scope = ASRNextLive(
                creator_id=creator,
                creator_name="离线测试",
                account_id=live.account_id,
                platform="bilibili",
                room_id="123",
                armed_after=live.created_at - timedelta(seconds=1),
                limit_cny=Decimal(1),
            )
            other = Content(creator_id=creator, kind="live", title="下一场", state="active")
            db.add(other)
            await db.flush()
            db.add(
                LiveSession(
                    content_id=other.id,
                    creator_id=creator,
                    account_id=live.account_id,
                    room_id="123",
                    platform_state="LIVE",
                    state="ACTIVE",
                    detected_at=live.ended_at,
                    clock_origin_at=live.ended_at,
                )
            )
            await db.flush()
            assert await resolve_next_live(db, scope) == sid
            marker.value = {
                "delete_recording_files": True,
                "recording_run_directories": [old.id.hex],
            }
            await db.flush()
            await _check_access(db, live, allowed=False)
            assert await resolve_next_live(db, scope) is None
            with pytest.raises(ValueError, match="录制已删除"):
                await source_task(db, sample, "PT-025")

            # 同一场次接回后即使再次结束，新运行也不在旧的删除计划内。
            db.add(_run(sid, 2))
            await db.flush()
            await _check_access(db, live, allowed=True)
            assert await resolve_next_live(db, scope) == sid
    finally:
        await database.dispose()


def _draft(content: UUID | None, kind: str) -> TaskDraft:
    return TaskDraft(
        task_id=uuid4(),
        kind=kind,
        queue="batch_analysis",
        workflow_key="live_final",
        workflow_version="1",
        scope_key=str(content or uuid4()),
        node_id=kind,
        semantic_inputs={},
        config_signature="fixture",
        content_id=content,
    )


def test_task_creation_rechecks_deletion_after_waiting_for_session_lock() -> None:
    asyncio.run(_race())


async def _race() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        config = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
        _, content, sid = await create_live(database)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live is not None
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = datetime.now(UTC)

        draft = _draft(content, "live.summary")
        async with database.session_factory.begin() as db:
            await db.get(LiveSession, sid, with_for_update=True)
            db.add(
                Setting(
                    key=f"history.deleted.live.{sid}",
                    value={"delete_recording_files": True, "recording_run_directories": []},
                )
            )
            await db.flush()
            creating = asyncio.create_task(runtime.create_task(draft))
            # 确认新任务实际等在当前事务的锁上，再提交删除，避免仅靠 sleep 猜测时序。
            waiting = text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
                "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            async with asyncio.timeout(5):
                while not await db.scalar(waiting):
                    assert not creating.done()
                    await asyncio.sleep(0.01)
        with pytest.raises(InvalidTaskInput, match="录制已删除"):
            await creating
        assert REAL_KINDS["PT-025"] in LIVE_TASK_KINDS
        for kind in LIVE_TASK_KINDS:
            with pytest.raises(InvalidTaskInput, match="录制已删除"):
                await runtime.create_task(_draft(content, kind))
        async with database.session_factory.begin() as db:
            assert await db.scalar(select(Task.id).where(Task.content_id == content)) is None
            assert not await db.scalar(
                select(Outbox.id).where(Outbox.payload["task_id"].astext == str(draft.task_id))
            )
        # 内容归属相同的非直播任务仍按原规则创建。
        await runtime.create_task(_draft(content, "runtime.fake"))
        replay = await runtime.create_task(_draft(None, REVIEW_KIND))
        assert replay.task.content_id is None
        async with database.session_factory.begin() as db:
            db.add(_run(sid, 1))
        view = await runtime.create_task(draft)
        assert view.task.id == draft.task_id
    finally:
        await database.dispose()
