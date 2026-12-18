"""五路合成录制持续运行和共用限容盘验收，仅由 --concurrent-check 调用。"""

import asyncio
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryFile
from uuid import UUID

from live_fixture import create_live, synthetic
from sqlalchemy import func, select

from finintel.db.models import RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.archive_check import check_run
from finintel.recording.capacity import reserve_capacity
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Video
from finintel.recording.playback import _videos, playback_index
from finintel.recording.rolling import RollingPolicy, StoragePressure
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor

ROOT = Path("/pressure")
MIB = 1024**2
SOAK = os.getenv("M102_CASE") == "--soak-check"
SECONDS = 1800 if SOAK else 132
RATE = 6 if SOAK else 1
WALL = SECONDS // RATE
LANES = 5
POLICY = RollingPolicy(reserve_bytes=32 * MIB, readrate=RATE, feed_parts=SECONDS)


def check_mount() -> None:
    mounts = Path("/proc/mounts").read_text().splitlines()
    if not any(line.split()[1:3] == [str(ROOT), "tmpfs"] for line in mounts):
        raise RuntimeError("仅允许独立内存盘")
    if shutil.disk_usage(ROOT).total != (1024 if SOAK else 128) * MIB:
        raise RuntimeError("内存盘容量不符")


def sample_processes(pids: set[int]) -> tuple[int, float]:
    """仅采样临时容器内五个子进程。RSS 相加会重复计算共享页。"""
    pages = ticks = 0
    for pid in pids:
        proc = Path("/proc") / str(pid)
        assert (proc / "comm").read_text().strip() == "ffmpeg"
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        assert fields[0] != "Z"
        ticks += int(fields[11]) + int(fields[12])
        pages += int(fields[21])
    return pages * os.sysconf("SC_PAGE_SIZE"), ticks / os.sysconf("SC_CLK_TCK")


async def challenge(db: Database, creator: UUID, sid: UUID, source: bytes) -> None:
    recorder = RecorderSupervisor(ROOT, PgLeaseStore(db), rolling=POLICY)
    try:
        await recorder.capture(Session(sid, datetime.now(UTC)), creator, source, start_ms=0)
    except LeaseConflict as exc:
        if "持锁" not in str(exc):
            raise
    else:
        raise AssertionError("同博主重复启动")
    other, _, new_sid = await create_live(db)
    # 可用空间仍高于运行保留线，但低于新录制需要的四倍输入预估。
    with TemporaryFile(dir=ROOT) as filler:
        size = shutil.disk_usage(ROOT).free - POLICY.reserve_bytes - 3 * len(source)
        assert 0 < size < 96 * MIB
        block = bytes(MIB)
        for offset in range(0, size, MIB):
            await asyncio.to_thread(filler.write, block[: size - offset])
        await asyncio.to_thread(filler.flush)
        free = shutil.disk_usage(ROOT).free
        assert POLICY.reserve_bytes < free < POLICY.reserve_bytes + 4 * len(source)
        try:
            await recorder.capture(Session(new_sid, datetime.now(UTC)), other, source, start_ms=0)
        except StoragePressure:
            pass
        else:
            raise AssertionError("空间不足时新录制未被拒绝")
    async with db.session() as tx:
        assert (
            await tx.scalar(select(RecordingRun.id).where(RecordingRun.session_id == new_sid))
            is None
        )
    print("重复开录与低空间新增请求均被拒绝，临界余量(bytes)", free, flush=True)


async def probe_pool(root: Path, size: int) -> None:
    # 第六个目录单独核算足以启动，与五路共享时必须拒绝。
    floor = shutil.disk_usage(root).free - 2 * POLICY.startup_bytes(size)
    assert floor > POLICY.reserve_bytes
    probe = RollingPolicy(reserve_bytes=floor)
    try:
        with await reserve_capacity(root, probe, size):
            raise AssertionError("在录容量预留丢失")
    except StoragePressure as exc:
        if "录制空间不足" not in str(exc):
            raise


async def exercise(db: Database) -> None:
    lanes = [await create_live(db) for _ in range(LANES)]
    roots = {sid: ROOT / sid.hex if SOAK else ROOT for _, _, sid in lanes}
    if SOAK:
        for root in roots.values():
            await asyncio.to_thread(root.mkdir)
    inputs = [
        await asyncio.to_thread(
            synthetic, SECONDS, frequency=440 + i * 50, timeout=120 if SOAK else 45
        )
        for i in range(LANES)
    ]
    start = time.monotonic()
    identities: dict[UUID, tuple[UUID, int, int]] = {}
    progress: dict[UUID, int] = {}
    challenged = False
    samples = 0
    peak_rss = 0
    first_sample = last_sample = cpu_seconds = 0.0
    beats: dict[UUID, set[datetime]] = {sid: set() for _, _, sid in lanes}
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(
                RecorderSupervisor(roots[sid], PgLeaseStore(db), rolling=POLICY).capture(
                    Session(sid, datetime.now(UTC)), creator, source, start_ms=0
                )
            )
            for (creator, _, sid), source in zip(lanes, inputs, strict=True)
        ]
        while not any(t.done() for t in tasks):
            await asyncio.sleep(2)
            async with db.session() as tx:
                rows = (
                    await tx.execute(
                        select(RecordingRun, RecordingLease)
                        .join(RecordingLease, RecordingLease.session_id == RecordingRun.session_id)
                        .where(
                            RecordingLease.expires_at > func.clock_timestamp(),
                            RecordingRun.ended_at.is_(None),
                        )
                    )
                ).all()
            elapsed = time.monotonic() - start
            if any(t.done() for t in tasks):
                break
            if elapsed < 10 and (
                len(rows) != LANES or any("pid" not in r.process_info for r, _ in rows)
            ):
                continue
            assert len(rows) == LANES
            for run, lease in rows:
                assert lease.owner_id == str(run.id)
                assert lease.fence == run.fence
                beats[run.session_id].add(lease.heartbeat_at)
                info = run.process_info
                key = (run.id, run.fence, info["pid"])
                assert identities.setdefault(run.session_id, key) == key
                end = info.get("last_end_ms", 0)
                assert end >= progress.get(run.session_id, 0)
                progress[run.session_id] = end
            pids = {key[2] for key in identities.values()}
            assert len(pids) == LANES
            if elapsed <= WALL - 3:
                rss, cpu_seconds = await asyncio.to_thread(sample_processes, pids)
                peak_rss = max(peak_rss, rss)
                first_sample = first_sample or elapsed
                last_sample = elapsed
            samples += 1
            if SOAK and samples % 10 == 1:
                await probe_pool(ROOT, len(inputs[0]))
                challenged = True
            if not SOAK and not challenged and min(progress.values()) > 0:
                await challenge(db, lanes[0][0], lanes[0][2], inputs[0])
                challenged = True
            if samples % 10 == 0:
                print("并发采样", samples, "最小提交终点(ms)", min(progress.values()), flush=True)
    assert challenged
    assert min(progress.values()) >= (SECONDS - 42) * 1000
    async with db.session() as tx:
        runs = (await tx.scalars(select(RecordingRun))).all()
        assert len(runs) == LANES
        overlap = (
            min(r.ended_at for r in runs if r.ended_at) - max(r.started_at for r in runs)
        ).total_seconds()
    assert overlap >= WALL - 12
    assert last_sample - first_sample >= WALL - 12
    assert min(map(len, beats.values())) >= (45 if SOAK else 20)
    print(
        "五路进程采样跨度(s)",
        round(last_sample - first_sample, 3),
        "最少心跳时间点",
        min(map(len, beats.values())),
        "FFmpeg RSS合计采样峰值(bytes)",
        peak_rss,
        "末次采样累计CPU秒",
        round(cpu_seconds, 3),
        flush=True,
    )
    seen: set[UUID] = set()
    for (_, content, sid), task in zip(lanes, tasks, strict=True):
        result = task.result()
        assert not result.gaps
        assert len(result.spools) == SECONDS // 6
        index = await playback_index(db, sid)
        assert len(index.items) == (SECONDS + 59) // 60
        assert [(s.kind, s.start_ms, s.end_ms) for s in index.items] == [
            ("VIDEO", v.start_ms, v.end_ms) for v in result.videos
        ]
        async with db.session() as tx:
            rows_by_time = (await tx.execute(_videos(sid))).all()
        clips = []
        for seg, art, blob, owner, _ in sorted(rows_by_time, key=lambda r: r[0].start_ms):
            assert owner.id == result.run_id
            assert art.content_id == content
            assert blob.id not in seen
            seen.add(blob.id)
            clips.append(
                (
                    Video(
                        Path(blob.relative_path).name,
                        blob.sha256,
                        blob.size_bytes,
                        seg.start_ms,
                        seg.end_ms,
                    ),
                    blob,
                )
            )
        run = next(r for r in runs if r.id == result.run_id)
        assert run.state == "RECONNECT_WAIT"
        assert run.process_info["audio_batches"] == (SECONDS + 29) // 30
        await asyncio.to_thread(check_run, roots[sid], run, clips)
    if SOAK:
        size = len(inputs[0])
        free = shutil.disk_usage(ROOT).free
        with await reserve_capacity(ROOT, RollingPolicy(reserve_bytes=free - 5 * size), size):
            print("五路结束后已释放启动预算")
    print(
        "PASS: 五路持续录制，重叠秒",
        round(overlap, 3),
        "采样轮次",
        samples,
        "独立录像片",
        len(seen),
        "盘占用(bytes)",
        shutil.disk_usage(ROOT).used,
    )


async def main() -> None:
    if not __debug__ or os.getpid() != 1:
        raise RuntimeError("要求临时容器及断言")
    await asyncio.to_thread(check_mount)
    db = Database(DatabaseSettings(dsn=os.environ["M102_TEMP_DSN"]))
    try:
        async with asyncio.timeout(1800 if SOAK else 480):
            await exercise(db)
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
