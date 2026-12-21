"""只使用隔离 PG17 验证列表总数与游标、筛选条件相互独立。"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from finintel.collection.creator_api import build_creator_router
from finintel.db.models import (
    AuditLog,
    Content,
    Creator,
    LiveSession,
    PlatformAccount,
    RecordingRun,
    TaskAttempt,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_read import build_live_router
from finintel.runtime.api import mount_runtime_routes
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskDraft

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_filtered_pagination() -> None:
    asyncio.run(_scenario())


async def _scenario() -> None:
    db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    app = FastAPI()

    async def allow() -> None:
        pass

    app.include_router(
        build_creator_router(
            db,
            lambda value: hashlib.sha256(value).hexdigest(),
            require_session=allow,
            require_csrf=allow,
        )
    )
    app.include_router(build_live_router(db, allow))
    runtime = mount_runtime_routes(
        app,
        db,
        load_runtime_config(ROOT),
        require_session=allow,
        require_csrf=allow,
    )
    marker = uuid4().hex[:10]
    creator, account = uuid4(), uuid4()
    now = datetime.now(UTC)
    try:
        async with db.session_factory.begin() as session:
            session.add_all(
                [
                    Creator(id=creator, name=marker + "甲"),
                    Creator(name=marker + "乙", active=False),
                    Creator(name=marker + "丙"),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    PlatformAccount(
                        id=account, creator_id=creator, platform="douyin", external_uid=marker
                    ),
                    PlatformAccount(creator_id=creator, platform="bilibili", external_uid=marker),
                ]
            )
            await session.flush()
            for state, run_state in (
                ("CLOSED", "STOPPED"),
                ("CLOSED", "FAILED"),
                ("SUSPECT_END", None),
            ):
                live_id = uuid4()
                content = uuid4()
                session.add(
                    Content(
                        id=content, creator_id=creator, kind="live", title=marker, state="active"
                    )
                )
                await session.flush()
                session.add(
                    LiveSession(
                        id=live_id,
                        account_id=account,
                        creator_id=creator,
                        content_id=content,
                        room_id="1",
                        state=state,
                        platform_state="OFFLINE",
                        detected_at=now,
                        clock_origin_at=now,
                    )
                )
                await session.flush()
                if run_state:
                    session.add(
                        RecordingRun(
                            session_id=live_id,
                            run_no=1,
                            fence=1,
                            state=run_state,
                            started_at=now,
                            ended_at=now,
                            process_info={"deferred_archive": {}, "recorded_media_ms": 1234}
                            if run_state == "STOPPED"
                            else {},
                        )
                    )
            session.add(
                AuditLog(
                    actor="local",
                    operation="after_live.expired",
                    object_id=creator,
                    changes={"session_id": str(live_id), "action": "disable"},
                )
            )
        for i in range(3):
            task = await runtime.create_task(
                TaskDraft(
                    kind=marker,
                    queue="batch_analysis",
                    workflow_key="runtime_test",
                    workflow_version="1",
                    scope_key=marker,
                    node_id="fake",
                    semantic_inputs={"index": i},
                    config_signature="test",
                )
            )
        async with db.session_factory.begin() as session:
            session.add_all(
                [
                    TaskAttempt(
                        task_id=task.task.id,
                        attempt_no=i,
                        fence=i,
                        state="FAILED",
                        dispatch_generation=task.task.dispatch_generation,
                    )
                    for i in (1, 2)
                ]
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for path, params, expected in [
                ("/creators", {"q": marker}, 3),
                ("/creators", {"q": marker, "status": "unbound"}, 2),
                ("/creators", {"q": marker, "status": "enabled"}, 2),
                ("/creators", {"q": marker, "status": "disabled"}, 1),
                ("/creators", {"q": marker, "status": "expired"}, 1),
                (
                    "/live-sessions",
                    {"creator_id": str(creator), "platform": "douyin", "state": "CLOSED"},
                    2,
                ),
                ("/live-sessions", {"creator_id": str(creator), "platform": "bilibili"}, 0),
                ("/live-sessions", {"creator_id": str(creator), "state": "ACTIVE"}, 1),
                ("/live-sessions", {"creator_id": str(creator), "state": "recorded"}, 1),
                ("/live-sessions", {"creator_id": str(creator), "state": "recording_error"}, 1),
                ("/api/v1/tasks", {"kind": marker, "q": marker}, 3),
                (f"/api/v1/tasks/{task.task.id}/attempts", {}, 2),
            ]:
                first = (
                    (await client.get(path, params={**params, "limit": 1}))
                    .raise_for_status()
                    .json()
                )
                assert first["total_count"] == expected, (path, params, first)
                assert len(first["items"]) == min(1, expected)
                if expected > 1:
                    second = (
                        (
                            await client.get(
                                path, params={**params, "limit": 1, "cursor": first["next_cursor"]}
                            )
                        )
                        .raise_for_status()
                        .json()
                    )
                    assert second["total_count"] == expected
                    assert second["items"] != first["items"]
                    if path == "/live-sessions":
                        rest = (
                            (
                                await client.get(
                                    path, params={**params, "exclude_id": first["items"][0]["id"]}
                                )
                            )
                            .raise_for_status()
                            .json()
                        )
                        assert rest["total_count"] == 1
                        assert rest["items"] == second["items"]
                else:
                    assert first["next_cursor"] is None
    finally:
        await db.dispose()
