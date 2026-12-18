"""在独立 tmpfs 上让五个采集进程同时竞争两份启动容量。"""

import asyncio
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from live_fixture import create_live, synthetic
from sqlalchemy import func, select

from finintel.db.models import RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.capacity import reserve_capacity
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.rolling import RollingPolicy, StoragePressure
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor

ROOT = Path("/pressure")
SOURCE = Path("/tmp/source.ts")


async def barrier(state: str) -> None:
    print(state, flush=True)
    if await asyncio.to_thread(sys.stdin.readline) != "go\n":
        raise RuntimeError("验收主进程已退出")


async def hold(ticket: Ticket) -> None:
    await barrier("held")


async def worker(db: Database, floor: int) -> None:
    creator, _, sid = await create_live(db)
    source = await asyncio.to_thread(SOURCE.read_bytes)
    root = ROOT
    if os.getenv("M102_CASE") == "--volume-check":
        root = ROOT / sid.hex
        await asyncio.to_thread(root.mkdir)
    recorder = RecorderSupervisor(
        root, PgLeaseStore(db), rolling=RollingPolicy(reserve_bytes=floor)
    )
    await barrier("ready")
    try:
        result = await recorder.capture(
            Session(sid, datetime.now(UTC)), creator, source, start_ms=0, before_start=hold
        )
    except StoragePressure:
        print("denied", flush=True)
        return
    assert result.videos
    assert not result.gaps
    print("sealed", flush=True)


async def receive(process: asyncio.subprocess.Process) -> str:
    assert process.stdout
    return (await process.stdout.readline()).decode().strip()


def release(process: asyncio.subprocess.Process) -> None:
    assert process.stdin
    process.stdin.write(b"go\n")


async def challenge(db: Database) -> None:
    data = await asyncio.to_thread(synthetic, 40)
    await asyncio.to_thread(SOURCE.write_bytes, data)
    budget = 4 * len(data)
    floor = shutil.disk_usage(ROOT).free - 2 * budget - budget // 2
    assert floor > 0
    workers: list[asyncio.subprocess.Process] = []
    try:
        for _ in range(5):
            workers.append(
                await asyncio.create_subprocess_exec(
                    sys.executable,
                    __file__,
                    str(floor),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                )
            )
        assert await asyncio.gather(*(receive(p) for p in workers)) == ["ready"] * 5
        for p in workers:
            release(p)
        states = await asyncio.gather(*(receive(p) for p in workers))
        assert sorted(states) == ["denied"] * 3 + ["held"] * 2, states
        async with db.session() as tx:
            assert await tx.scalar(select(func.count()).select_from(RecordingRun)) == 2
        if os.getenv("M102_CASE") == "--volume-check":
            # 两个准入者仍持锁。另一文件系统应能独立使用仅够一路的余量。
            other = SOURCE.parent
            assert (await asyncio.to_thread(other.stat)).st_dev != (
                await asyncio.to_thread(ROOT.stat)
            ).st_dev
            policy = RollingPolicy(reserve_bytes=shutil.disk_usage(other).free - budget * 2)
            with await reserve_capacity(other, policy, len(data)):
                print("不同文件系统独立准入")
        for p, state in zip(workers, states, strict=True):
            if state == "held":
                release(p)
        assert await asyncio.gather(*(p.wait() for p in workers)) == [0] * 5
        assert (
            sorted(await asyncio.gather(*(receive(p) for p in workers)))
            == [""] * 3 + ["sealed"] * 2
        )
        print("五进程竞争，两路准入封存，三路拒绝，仅创建两条录制记录", budget, floor)
    finally:
        for p in workers:
            if p.returncode is None:
                p.kill()
            await p.wait()


def check_mount() -> None:
    assert any(
        line.split()[1:3] == [str(ROOT), "tmpfs"]
        for line in Path("/proc/mounts").read_text().splitlines()
    )
    assert shutil.disk_usage(ROOT).total == 32 * 1024**2


async def main() -> None:
    check_mount()
    db = Database(DatabaseSettings(dsn=os.environ["M102_TEMP_DSN"]))
    try:
        async with asyncio.timeout(90):
            if len(sys.argv) == 1:
                await challenge(db)
            else:
                await worker(db, int(sys.argv[1]))
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
