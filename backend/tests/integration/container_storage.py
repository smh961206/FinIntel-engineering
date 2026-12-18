"""仅在 --storage-check 的临时容器内运行，压力写入限于独立的 32 MiB tmpfs。"""

import asyncio
import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from container_restart import ContinuousInput
from live_fixture import create_live, synthetic
from sqlalchemy import select

from finintel.db.models import RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.diagnostics import diagnose_tail
from finintel.recording.dispatch import _manifest, _read
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.playback import playback_index
from finintel.recording.rolling import RollingPolicy, StoragePressure
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.recording.tail import verify_tail

MIB = 1024**2
LIMITED = Path("/pressure")
RESERVE = 16 * MIB


def consume_space() -> None:
    # 不接受调用方路径，限制挂载类型、容量和最大写入量。
    if not any(
        line.split()[1:3] == [str(LIMITED), "tmpfs"]
        for line in Path("/proc/mounts").read_text().splitlines()
    ):
        raise RuntimeError("需要独立 tmpfs")
    if shutil.disk_usage(LIMITED).total != 32 * MIB:
        raise RuntimeError("临时盘容量不符")
    with (LIMITED / "fixture").open("xb") as out:
        out.write(bytes(17 * MIB))
    assert shutil.disk_usage(LIMITED).free < RESERVE


class PressureStore(PgLeaseStore):
    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        await super().update(ticket, info, terminal=terminal)
        if info.get("sealed_videos") and not terminal:
            await asyncio.to_thread(consume_space)


def damaged_copy(root: Path, run: RecordingRun) -> Path:
    copy = root / "damaged"
    target = copy / run.id.hex
    shutil.copytree(LIMITED / run.id.hex, target)
    # 等长改动只能由摘要检测，原合成样本保持不变。
    with (target / "video-000000.mkv").open("r+b") as stream:
        byte = stream.read(1)
        stream.seek(0)
        stream.write(bytes([byte[0] ^ 1]))
    try:
        verify_tail(copy, run)
    except ValueError as exc:
        if "摘要" not in str(exc):
            raise
    else:
        raise AssertionError("损坏片被接受")
    return copy


async def pressure(db: Database, root: Path) -> None:
    creator, _, sid = await create_live(db)
    source = await asyncio.to_thread(synthetic, 80)
    policy = RollingPolicy(reserve_bytes=RESERVE)
    recorder = ContinuousInput(LIMITED, PressureStore(db), rolling=policy)
    session = Session(sid, datetime.now(UTC))
    try:
        await recorder.capture(session, creator, source, start_ms=0)
    except StoragePressure:
        pass
    else:
        raise AssertionError("低空间未停止进流")
    async with db.session() as tx:
        run = (await tx.scalars(select(RecordingRun).where(RecordingRun.session_id == sid))).one()
    assert run.state == "INTERRUPTED"
    folder = LIMITED / run.id.hex
    records = await asyncio.to_thread(_manifest, folder, run)
    assert len(records) == 10
    for offset in (0, 5):
        assert (
            len(await asyncio.to_thread(_read, folder, offset, records[offset : offset + 5])) == 5
        )
    assert len((await asyncio.to_thread(verify_tail, LIMITED, run)).videos) == 1
    report = await diagnose_tail(db, LIMITED, run.id, decode=True)
    first, tail = report.findings
    assert (first.status, first.decode) == ("MATCH", "DECODED")
    assert (tail.status, tail.decode) == ("NO_DIGEST", "NOT_RUN")
    assert report.needs_review
    copy = await asyncio.to_thread(damaged_copy, root, run)
    broken = await diagnose_tail(db, copy, run.id, decode=True)
    assert (broken.findings[0].status, broken.findings[0].decode) == ("CORRUPT", "NOT_RUN")
    cli = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "finintel.entrypoints.diagnose_tail",
        str(run.id),
        "--decode",
        env={
            **os.environ,
            "FININTEL_DATABASE_URL": os.environ["M102_TEMP_DSN"],
            "FININTEL_MEDIA_DIR": str(copy),
        },
        stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await cli.communicate()
    assert cli.returncode == 1
    assert json.loads(output)["review_actions"] == broken.review_actions
    assert set(broken.review_actions) == {first.name, tail.name, "run"}
    assert not (await playback_index(db, sid)).items
    try:
        await recorder.capture(session, creator, source, start_ms=0)
    except StoragePressure:
        pass
    else:
        raise AssertionError("低空间未阻止新录制")
    async with db.session() as tx:
        assert (
            await tx.scalars(select(RecordingRun.id).where(RecordingRun.session_id == sid))
        ).one() == run.id
    assert len((await asyncio.to_thread(verify_tail, LIMITED, run)).videos) == 1
    # 仅释放独立内存盘中测试创建的占位文件，业务媒体从未挂载。
    await asyncio.to_thread((LIMITED / "fixture").unlink)
    other, _, next_sid = await create_live(db)
    fresh = await RecorderSupervisor(LIMITED, PgLeaseStore(db), rolling=policy).capture(
        Session(next_sid, datetime.now(UTC)), other, source, start_ms=0
    )
    assert len(fresh.videos) == 2
    assert not (await diagnose_tail(db, LIMITED, fresh.run_id)).needs_review
    assert (await diagnose_tail(db, LIMITED, run.id)).findings[1].status == "NO_DIGEST"
    print("PASS: 压力中断、拒绝开录、损坏与无摘要复核、释放占位后重新开录", flush=True)


async def long_recording(db: Database, root: Path) -> None:
    creator, _, sid = await create_live(db)
    source = await asyncio.to_thread(synthetic, 1800, timeout=90)
    result = await RecorderSupervisor(root, PgLeaseStore(db)).capture(
        Session(sid, datetime.now(UTC)), creator, source, start_ms=0
    )
    index = await playback_index(db, sid)
    assert len(result.spools) == 300
    assert len(index.items) == 30
    assert [(s.kind, s.start_ms, s.end_ms) for s in index.items] == [
        ("VIDEO", v.start_ms, v.end_ms) for v in result.videos
    ]
    assert not result.gaps
    assert abs(result.videos[-1].end_ms - 1800000) < 1000
    report = await diagnose_tail(db, root, result.run_id)
    assert not report.needs_review
    print("PASS: 加速合成 30 分钟，300 个 TS，30 个 MKV，终点(ms)", result.videos[-1].end_ms)


async def main() -> None:
    if not __debug__ or os.getpid() != 1:
        raise RuntimeError("要求临时容器及断言")
    root = Path("/tmp/storage-check")
    await asyncio.to_thread(root.mkdir, mode=0o700)
    db = Database(DatabaseSettings(dsn=os.environ["M102_TEMP_DSN"]))
    try:
        async with asyncio.timeout(180):
            await pressure(db, root)
            await long_recording(db, root)
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
