"""真实本地 FFmpeg：已公布 TS/MKV 前缀不变，在线重启后继续派生。"""

import asyncio
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from finintel.recording.lease import Ticket
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream


class Store:
    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.prefix = asyncio.Event()
        self.restarted = asyncio.Event()
        self.advanced = asyncio.Event()
        self.terminal: str | None = None

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        self.info.update(info)
        self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1, True)
        return self.ticket

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        self.info.update(info)
        self.terminal = terminal
        if info.get("sealed_videos"):
            self.prefix.set()
        if info.get("processor_restart_count"):
            self.restarted.set()
        if info.get("last_end_ms", 0) > 90_000:
            self.advanced.set()


def test_restarts_online_after_published_video_and_ts_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=5:duration=100",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=100",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            "10",
            "-bf",
            "0",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "flv",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=25,
    ).stdout

    async def exercise() -> None:
        store = Store()
        children = []
        spawn = asyncio.create_subprocess_exec

        async def tracked(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            child = await spawn(*args, **kwargs)
            children.append(child)
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
        old: dict[str, bytes] = {}

        async def chunks() -> AsyncIterator[bytes]:
            boundary = len(source) * 3 // 4
            yield source[:boundary]
            await asyncio.wait_for(store.prefix.wait(), timeout=20)
            folder = tmp_path / store.ticket.run_id.hex
            old["spool-000000.ts"] = (folder / "spool-000000.ts").read_bytes()
            old["video-000000.mkv"] = (folder / "video-000000.mkv").read_bytes()
            children[0].kill()
            await children[0].wait()
            yield source[boundary:]
            await asyncio.wait_for(store.restarted.wait(), timeout=15)
            # 上游保持直播，等重新派生的可播前缀超过原来的 60 秒。
            await asyncio.wait_for(store.advanced.wait(), timeout=20)

        async def prepare(ticket: Ticket) -> None:
            return None

        result = await RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        folder = tmp_path / result.run_id.hex
        assert len(children) >= 2
        assert store.info["processor_restart_count"] == 1
        assert store.terminal == "STOPPED"
        assert store.info["media_validation_state"] is None
        assert result.videos[-1].end_ms >= 99_000
        assert (folder / "capture-input.flv").read_bytes() == source
        assert all((folder / name).read_bytes() == data for name, data in old.items())

    asyncio.run(exercise())
