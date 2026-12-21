"""真实调度入口、合成媒体和隔离的空网络适配器。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from live_fixture import create_live, synthetic
from pydantic import SecretStr
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import Creator, LiveSession, MediaSegment, PlatformAccount, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.recording.dispatch import dispatch_audio
from finintel.recording.lease import PgLeaseStore
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.runtime.config import load_runtime_config

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要独立 PG17"),
]


def test_restart(tmp_path: Path) -> None:
    asyncio.run(exercise(tmp_path))


async def exercise(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    provider = DeepSeekASRProvider(
        root,
        SecretStr("fixture"),
        rate_per_hour=Decimal("0.78"),
        price_version="fixture",
        transport=httpx.MockTransport(lambda _: httpx.Response(400)),
    )
    try:
        creator, _, sid = await create_live(database)
        capture = await RecorderSupervisor(root, PgLeaseStore(database)).capture(
            Session(sid, datetime.now(UTC)), creator, synthetic(68), start_ms=0
        )
        async with database.session_factory.begin() as db:
            c = await db.get(Creator, creator)
            live = await db.get(LiveSession, sid)
            assert c
            assert live
            account = await db.get(PlatformAccount, live.account_id)
            run = await db.get(RecordingRun, capture.run_id)
            assert account
            assert run
            c.name = "申明辉"
            live.room_id = account.room_id = "8877477"
            run.state = "STOPPED"
            run.process_info = {**run.process_info, "synthetic": False, "continuous": True}
        repo = ROOT
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(repo),
            config_dir=repo / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=provider,
            real_sessions=(sid,),
        )
        args = (app.runtime, stack.providers, root, capture.run_id)
        with patch("finintel.recording.dispatch.pauses", return_value=[(64000, 80000)]):
            # 模拟第一批已投递、重启后同一轮补齐至少两批。
            with patch("finintel.recording.dispatch._batches", return_value=[(0, 5)]):
                tasks = await dispatch_audio(*args, real_sessions=(sid,), missing_only=True)
            tasks += await dispatch_audio(*args, real_sessions=(sid,), missing_only=True)
        assert len(tasks) >= 3
        with patch(
            "finintel.recording.dispatch.pauses", side_effect=AssertionError("不能重新检测")
        ):
            assert not await dispatch_audio(*args, real_sessions=(sid,), missing_only=True)
            replay = await dispatch_audio(*args, real_sessions=(sid,))
            assert [t.task.id for t in replay] == [t.task.id for t in tasks]
        async with database.session() as db:
            parts = list(
                await db.scalars(
                    select(MediaSegment)
                    .where(MediaSegment.run_id == capture.run_id, MediaSegment.track == "audio")
                    .order_by(MediaSegment.sequence_no)
                )
            )
            assert [a.sequence_no for a in parts] == list(range(len(tasks)))
            assert 67000 <= parts[-1].end_ms <= 69000
            assert parts[0].end_ms == parts[1].start_ms
            assert parts[0].end_ms - parts[0].start_ms == 4880
    finally:
        await provider.close()
        await database.dispose()
