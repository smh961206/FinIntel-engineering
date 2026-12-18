"""临时 PG17、假平台和合成 FLV，真实 FFmpeg 及私有套接字。"""

import asyncio
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_bili_start import _flv

from finintel.auth.bili_media import serve_media
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import IdentityAdapter, PlatformSessions, Verdict
from finintel.collection.live_sessions import observe_session
from finintel.collection.rooms import Observation
from finintel.db.models import (
    Creator,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.automatic import AutoRecorder

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize(
    ("platform", "restart"), [("bilibili", False), ("douyin", False), ("bilibili", True)]
)
def test_auto_record(tmp_path: Path, platform: Platform, restart: bool) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, restart))


async def verify(root: Path, platform: Platform, restart: bool) -> None:
    database = Database(
        DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"], pool_size=1, max_overflow=0)
    )
    source = _flv(12)
    store = Mock(spec=PlatformCredentialStore)
    store.active = AsyncMock(
        return_value=ActiveCredential(platform, uuid4(), "fixture", b"fixture", "VALID", None)
    )
    store.record_check = AsyncMock(return_value=True)
    store.decrypt.return_value = b"fixture"
    identity = Mock(spec=IdentityAdapter)
    identity.verify = AsyncMock(return_value=Verdict.VALID)
    sessions = PlatformSessions(store, identity)
    lease = await sessions.acquire(platform)
    douyin = platform == "douyin"
    creator = Creator(id=uuid4(), name="自动录制测试")
    account = PlatformAccount(
        id=uuid4(),
        creator_id=creator.id,
        platform=platform,
        external_uid=str(creator.id.int),
        room_id=None if douyin else "123",
        web_rid="123" if douyin else None,
        platform_user_id="12345" if douyin else None,
        room_binding_state="VERIFIED",
        live_enabled=True,
    )
    cursor = MonitorCursor(account_id=account.id, kind="live", state="LIVE", cursor_data={})
    try:
        async with database.session_factory.begin() as db:
            db.add(creator)
            await db.flush()
            db.add(account)
            await db.flush()
            db.add(cursor)
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("finintel.auth.bili_media.relay", new_callable=AsyncMock) as relay,
        ):
            path = Path(directory) / "media.sock"

            async def send(
                url: str, resolve: object, writer: asyncio.StreamWriter, **kwargs: object
            ) -> None:
                assert kwargs["room"] == "123"
                assert kwargs["continuous"]
                assert kwargs.get("platform", "bilibili") == platform
                writer.write(b"200\n" + source)
                await writer.drain()

            relay.side_effect = send
            read = AsyncMock()
            failed_id = uuid4() if restart else None
            recorder = AutoRecorder(database, sessions, read, root, path, platform, failed_id)
            async with await serve_media(
                path, AsyncMock(), None, platform=platform, continuous=True
            ):
                for n in (1, 2):
                    single = str(900 + n) if douyin else None
                    async with database.session_factory.begin() as db:
                        now = datetime.now(UTC)
                        current = await db.get(MonitorCursor, cursor.id)
                        assert current
                        data = await observe_session(
                            db, creator, account, current, Observation("LIVE", single, "123"), now
                        )
                        session_id = UUID(str(data["session_id"]))
                        current.cursor_data = {
                            **data,
                            "revision": account.room_binding_revision,
                            "provider_room_id": single,
                            "checked": now.isoformat(),
                        }
                        current.last_success_at = now
                        if failed_id and n == 1:
                            live = await db.get(LiveSession, session_id)
                            assert live
                            live.clock_origin_at = now - timedelta(seconds=10)
                            db.add(
                                RecordingRun(
                                    id=failed_id,
                                    session_id=session_id,
                                    run_no=1,
                                    fence=1,
                                    state="FAILED",
                                    started_at=now - timedelta(seconds=9),
                                    ended_at=now,
                                    process_info={
                                        "synthetic": False,
                                        "continuous": True,
                                        "media_started": True,
                                        "media_requested": True,
                                        "stop_reason": "FAILURE",
                                    },
                                )
                            )
                            db.add(
                                RecordingLease(
                                    session_id=session_id,
                                    creator_id=creator.id,
                                    owner_id=str(failed_id),
                                    fence=1,
                                    expires_at=now,
                                    heartbeat_at=now,
                                )
                            )
                            failed_folder = root / failed_id.hex
                            failed_folder.mkdir()
                            (failed_folder / "video-000000.mkv").write_bytes(b"unsealed")
                    if douyin:
                        room = {
                            "id_str": single,
                            "owner": {"sec_uid": account.external_uid},
                            "status": 2,
                            "stream_url": {
                                "flv_pull_url": {
                                    "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                                }
                            },
                        }
                        read.return_value = {"status_code": 0, "data": {"data": [room]}}
                    else:
                        codec = {
                            "codec_name": "avc",
                            "current_qn": 80,
                            "drm": False,
                            "base_url": "/test.flv?",
                            "url_info": [
                                {"host": "https://test.bilivideo.com", "extra": "fixture=1"}
                            ],
                        }
                        stream = {
                            "protocol_name": "http_stream",
                            "format": [{"format_name": "flv", "codec": [codec]}],
                        }
                        read.return_value = {
                            "code": 0,
                            "data": {
                                "live_status": 1,
                                "uid": account.external_uid,
                                "room_id": "123",
                                "is_locked": False,
                                "is_hidden": False,
                                "encrypted": False,
                                "playurl_info": {"playurl": {"stream": [stream]}},
                            },
                        }
                    await recorder(account, lease, session_id)
                    await recorder(account, lease, session_id)
                    await AutoRecorder(database, sessions, read, root, path, platform, failed_id)(
                        account, lease, session_id
                    )
                    assert relay.await_count == read.await_count == n
                    async with database.session_factory.begin() as db:
                        runs = (
                            await db.scalars(
                                select(RecordingRun)
                                .where(RecordingRun.session_id == session_id)
                                .order_by(RecordingRun.run_no)
                            )
                        ).all()
                        run = runs[-1]
                        if failed_id and n == 1:
                            assert len(runs) == 2
                            assert runs[0].id == failed_id
                            assert runs[0].state == "FAILED"
                            assert run.fence > runs[0].fence
                            assert run.process_info["restart_failed_run"] == str(failed_id)
                            gap = await db.scalar(
                                select(RecordingGap).where(RecordingGap.session_id == session_id)
                            )
                            assert gap
                            assert gap.start_ms == 0
                            assert gap.end_ms == run.process_info["start_ms"]
                            assert gap.precision == "WALL_CLOCK_ESTIMATE"
                            assert (
                                root / failed_id.hex / "video-000000.mkv"
                            ).read_bytes() == b"unsealed"
                        else:
                            assert len(runs) == 1
                        assert run.state == "STOPPED", run.process_info.get("stop_reason")
                        assert await db.scalar(
                            select(MediaSegment.id).where(MediaSegment.run_id == run.id)
                        )
                        live = await db.get(LiveSession, session_id)
                        assert live
                        live.ended_at = datetime.now(UTC)
                        live.platform_state = "OFFLINE"
                        live.state = "CLOSED"
    finally:
        await database.dispose()
