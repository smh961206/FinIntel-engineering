"""真实调度入口、合成媒体和隔离的空网络适配器。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
from live_fixture import create_live, synthetic
from pydantic import SecretStr
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import (
    Creator,
    LiveSession,
    MediaSegment,
    PlatformAccount,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_media import seal_audio
from finintel.recording.audio import decode_spools
from finintel.recording.dispatch import audio_dispatch_confirmed, dispatch_audio
from finintel.recording.lease import PgLeaseStore
from finintel.recording.recovery import recover_page
from finintel.recording.session import Session
from finintel.recording.speech import divide
from finintel.recording.supervisor import RecorderSupervisor
from finintel.runtime.config import load_runtime_config

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要独立 PG17"),
]


def test_restart(tmp_path: Path) -> None:
    asyncio.run(exercise(tmp_path))


def test_reconnected_run_keeps_audio_positions_after_recording_deletion(tmp_path: Path) -> None:
    asyncio.run(exercise(tmp_path, reconnect=True))


async def exercise(root: Path, *, reconnect: bool = False) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    provider = DeepSeekASRProvider(
        root,
        SecretStr("fixture"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(lambda _: httpx.Response(400)),
    )
    try:
        creator, content, sid = await create_live(database)
        supervisor = RecorderSupervisor(root, PgLeaseStore(database))
        initial = Session(sid, datetime.now(UTC))
        capture = await supervisor.capture(
            initial,
            creator,
            synthetic(8, frequency=657) if reconnect else synthetic(68),
            start_ms=0,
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
            if not reconnect:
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
        if reconnect:
            # 同一批已按停顿拆成两段。旧清单丢失后，应按已登记的序号接续。
            old_id = capture.run_id
            source = await decode_spools(
                old_id, 0, 0, tuple(s.path.read_bytes() for s in capture.spools), tail=True
            )
            for piece in divide(source, [0, 64000, source.sample_count], 0):
                await seal_audio(database, root, piece)
            previous = capture.session.last_end_ms
            assert previous is not None
            resumed = capture.session.observe(
                "LIVE", datetime.now(UTC) + timedelta(seconds=1), matched_session=sid
            )
            later = await supervisor.capture(
                resumed, creator, synthetic(8, frequency=917), start_ms=previous + 5000
            )
            (root / old_id.hex).rename(root / "removed")
            key = f"history.deleted.live.{sid}"
            marker = {
                "interrupted_at": resumed.observed_at.isoformat(),
                "delete_recording_files": True,
                "recording_run_directories": [old_id.hex],
            }
            async with database.session_factory.begin() as db:
                old = await db.get(RecordingRun, old_id)
                current = await db.get(RecordingRun, later.run_id)
                assert old
                assert current
                assert old.process_info["audio_batches"] == 1
                old.state = "INTERRUPTED"
                old.process_info = {
                    k: v for k, v in old.process_info.items() if k != "manifest_sha256"
                } | {"synthetic": False, "continuous": True}
                current.state = "STOPPED"
                current.process_info = {
                    **current.process_info,
                    "synthetic": False,
                    "continuous": True,
                }
                db.add(Setting(key=key, value={"revision": 1}))
            # 纯隐藏、字符串布尔值及错误形状的清单均不能掩盖真实的文件缺失。
            for value in (
                {"revision": 1},
                {**marker, "delete_recording_files": "true"},
                {**marker, "recording_run_directories": old_id.hex},
                {**marker, "recording_run_directories": [old_id.hex, "bad"]},
                marker,
            ):
                async with database.session_factory.begin() as db:
                    row = await db.scalar(select(Setting).where(Setting.key == key))
                    assert row
                    row.value = value
                if value != marker:
                    with pytest.raises(FileNotFoundError):
                        await dispatch_audio(
                            app.runtime, stack.providers, root, old_id, real_sessions=(sid,)
                        )
            with pytest.raises(ValueError, match="封存范围"):
                await dispatch_audio(
                    app.runtime, stack.providers, root, old_id, real_sessions=(sid,)
                )
            completed: dict[UUID, str] = {}
            with patch("finintel.recording.recovery.dispatch_audio", wraps=dispatch_audio) as send:
                for _ in range(2):
                    await recover_page(
                        app.runtime,
                        stack.providers,
                        root,
                        real_sessions=(sid,),
                        completed_manifests=completed,
                    )
                send.assert_awaited_once_with(
                    app.runtime,
                    stack.providers,
                    root,
                    later.run_id,
                    missing_only=True,
                    real_sessions=(sid,),
                )
            async with database.session() as db:
                current = await db.get(RecordingRun, later.run_id)
                assert current
                assert audio_dispatch_confirmed(current.process_info)
                assert completed == {later.run_id: current.process_info["manifest_sha256"]}
                job = (
                    await db.scalars(
                        select(Task).where(
                            Task.content_id == content, Task.kind == "live_segment.asr"
                        )
                    )
                ).one()
                assert job.input_manifest["semantic_inputs"]["sequence_no"] == 2
            return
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
