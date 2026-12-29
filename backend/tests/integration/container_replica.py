"""只读挂载到重建测试容器。固定连接同一网络命名空间中的临时 PG，无配置入口。"""

import asyncio
import os
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import select

from finintel.db.models import RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording import reclaim, replica_policy
from finintel.recording.replica_policy import Release
from finintel.recording.replica_scheduler import cycle

ROOT = Path("/isolated")


async def main() -> None:
    sid = UUID(sys.argv[1])
    mode = sys.argv[2]
    if (
        not __debug__
        or mode not in ("rename", "unlink", "finish")
        or not await asyncio.to_thread(ROOT.is_mount)
        or (ROOT / "fixture").read_text() != sid.hex
    ):
        raise RuntimeError("只能从临时录制容器启动")
    database = Database(
        DatabaseSettings("postgresql+psycopg://finintel_app@127.0.0.1:5432/finintel")
    )
    media = ROOT / "media"
    release = Release(
        datetime.fromisoformat(sys.argv[3]),
        ROOT / "work",
        "isolated-container",
        m102_passed=True,
        reclaim=True,
    )
    try:
        async with database.session() as db:
            run = (
                await db.execute(select(RecordingRun).where(RecordingRun.session_id == sid))
            ).scalar_one()
            assert run.process_info["auto_identity"] == "fixture"
            assert (media / run.id.hex).is_dir()
        assert replica_policy.APPROVED is None
        with patch.object(replica_policy, "APPROVED", release):
            if mode == "finish":
                for status in ("TS_DONE", "INPUT_PLANNED", "DONE"):
                    assert await cycle(database, media, {}) == (sid, status)
                return
            if mode == "rename":
                assert await cycle(database, media, {}) == (sid, "TS_PLANNED")
            else:
                assert await cycle(database, media, {}, steps=1) == (sid, "ADVANCED")
            move = reclaim._move

            def interrupt(*args: Any, **kwargs: Any) -> None:
                assert args[2] == (mode == "unlink")
                move(*args, **kwargs)
                os._exit(72 if mode == "rename" else 73)

            with patch.object(reclaim, "_move", interrupt):
                await reclaim.advance(database, media, sid, release=release)
                raise AssertionError("未到达预设中断窗口")
    finally:
        await database.dispose()


if __name__ == "__main__":
    signal.alarm(150)
    asyncio.run(main())
