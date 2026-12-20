"""持续录制：上游写盘与本地派生进程分别监管，故障时从已写入输入在线重放。"""

import asyncio
import errno
import logging
import shutil
import subprocess
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .flv_timeline import FlvTimeline
from .input_journal import InputEvidence, InputJournal
from .lease import LeaseConflict, Ticket
from .online_replay import OnlineReplay
from .rolling import RollingIndex, StoragePressure

if TYPE_CHECKING:
    from .supervisor import FeedGuard, RecorderSupervisor, TrialStream

logger = logging.getLogger(__name__)
RESTART_LIMIT = 3
REPLAY_MARGIN = 512 * 1024**2
HANDOFF_DRAIN_SECONDS = 0.75


@dataclass
class Processor:
    process: asyncio.subprocess.Process
    feeder: asyncio.Task[bool]
    diagnostics: asyncio.Task[None]
    stderr: bytearray
    timeline: FlvTimeline | None

    @classmethod
    async def start(cls, folder: Path, fds: tuple[int, int], journal: InputJournal) -> "Processor":
        from .supervisor import _output

        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-fflags",
            "+discardcorrupt",
            "-n",
            "-protocol_whitelist",
            "pipe",
            "-f",
            journal.media_format,
            "-i",
            "pipe:0",
            *_output("video", "mkv", 60, resilient=True),
            *_output("spool", "ts", 6, resilient=True),
            cwd=folder,
            pass_fds=fds,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        stderr = bytearray()
        timeline = FlvTimeline(repair=True) if journal.media_format == "flv" else None

        async def feed() -> bool:
            assert process.stdin is not None
            delivered = False
            try:
                async for piece in journal.chunks():
                    if timeline is not None:
                        piece = timeline.feed(piece)
                    process.stdin.write(piece)
                    await process.stdin.drain()
                if timeline is not None and (tail := timeline.finish()):
                    process.stdin.write(tail)
                    await process.stdin.drain()
                delivered = True
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                process.stdin.close()
            await process.wait()
            return delivered

        async def drain() -> None:
            assert process.stderr is not None
            while chunk := await process.stderr.read(4096):
                stderr.extend(chunk)
                if len(stderr) > 8192:
                    del stderr[:-8192]

        return cls(
            process, asyncio.create_task(feed()), asyncio.create_task(drain()), stderr, timeline
        )

    async def close(self) -> None:
        if self.process.returncode is None:
            with suppress(ProcessLookupError):
                self.process.kill()
        await self.process.wait()
        self.feeder.cancel()
        await asyncio.gather(self.feeder, self.diagnostics, return_exceptions=True)


async def record_continuous(
    supervisor: "RecorderSupervisor",
    fds: tuple[int, int],
    folder: Path,
    ticket: Ticket,
    source: "TrialStream",
    index: RollingIndex,
    before_feed: "FeedGuard | None",
) -> tuple[InputEvidence, bool]:
    from .supervisor import RecorderProcessFailed, _identity, ffmpeg_failure_code

    if before_feed is not None:
        await before_feed()
    policy, store = supervisor.policy, supervisor.store
    media_format = source.media_format()
    pending: dict[str, object] | None = None
    evidence: InputEvidence | None = None
    check: asyncio.Task[dict[str, object] | None] | None = None
    processor: Processor | None = None
    replay: OnlineReplay | None = None
    attempt = 0
    ever_started = False
    validation_pending = False
    replay_failed = False
    clock = asyncio.get_running_loop().time
    heartbeat = next_check = next_start = clock()
    deadline: float | None = None

    def checkpoint(size: int, digest: str) -> None:
        nonlocal pending
        pending = {
            "size": size,
            "sha256": digest,
            **({"format": media_format} if media_format != "flv" else {}),
        }

    def publish_chunk() -> dict[str, object] | None:
        if replay is not None and not replay.sync():
            return None
        return index.checkpoint(publish_live=True)

    with InputJournal(
        folder,
        max_bytes=policy.max_spool_bytes,
        reserve_bytes=policy.reserve_bytes,
        media_format=media_format,
    ) as journal:
        # 网络输入在本地派生启动之前即写入原件；FFmpeg 初始化或重启不能拖延首录。
        producer = asyncio.create_task(journal.capture(source.chunks, checkpoint=checkpoint))
        try:
            # 首次启动即使失败，也必须进入原始输入采集。后续重启绝不阻塞上游生产者。
            try:
                processor = await Processor.start(folder, fds, journal)
                ever_started = True
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM):
                    raise
                attempt = 1
                next_start = clock() + 1
                validation_pending = True
                await store.update(
                    ticket,
                    {
                        "media_validation_state": "PENDING",
                        "ffmpeg_error_code": "START_FAILED",
                        "recoverable_failure": "RecorderProcessFailed",
                    },
                )
            if processor is not None:
                await store.update(
                    ticket, await asyncio.to_thread(_identity, processor.process.pid, folder.name)
                )
            while True:
                if (
                    replay is not None
                    and shutil.disk_usage(folder).free < policy.reserve_bytes + REPLAY_MARGIN
                ):
                    replay_failed = True
                await asyncio.to_thread(policy.check, folder)
                if producer.done() and evidence is None:
                    await producer
                    evidence = await journal.evidence(
                        str(ticket.run_id), str(ticket.session_id), ticket.fence
                    )
                    await store.update(
                        ticket,
                        {
                            "input_capture": evidence.metadata(),
                            "input_timing": journal.closed_timing(),
                            "media_started": True,
                            "input_first_media_at": journal.first_media_at.isoformat()
                            if journal.first_media_at
                            else None,
                            "input_last_media_at": journal.last_media_at.isoformat()
                            if journal.last_media_at
                            else None,
                            "input_elapsed_ms": journal.timeline.elapsed_ms
                            if journal.timeline is not None
                            else None,
                        },
                    )
                    # 已关闭原件可独立重放。自动录制只给当前派生短暂的正常退出时间，
                    # 不在旧采集租约内再等数分钟排空积压。
                    deadline = clock() + (
                        HANDOFF_DRAIN_SECONDS
                        if getattr(store, "defer_archive", False)
                        else max(30, min(300, journal.size / 2_000_000))
                    )
                if check is not None and check.done():
                    try:
                        result = check.result()
                    except (
                        OSError,
                        ValueError,
                        ArithmeticError,
                        subprocess.SubprocessError,
                    ) as exc:
                        logger.warning(
                            "录制媒体核验延期 session=%s type=%s",
                            ticket.session_id,
                            type(exc).__name__,
                        )
                        if not validation_pending:
                            await store.update(ticket, {"media_validation_state": "PENDING"})
                            validation_pending = True
                        # 重放前缀不一致时保留原件；不允许替换已公布媒体。
                        if replay is not None:
                            replay_failed = True
                        next_check = clock() + 5
                    else:
                        if result:
                            if validation_pending:
                                result["media_validation_state"] = None
                                validation_pending = False
                            await store.update(ticket, result)
                            heartbeat = clock() + 5
                        next_check = clock() + 1
                    check = None
                if (
                    processor is not None
                    and check is None
                    and (
                        processor.feeder.done()
                        or processor.process.returncode is not None
                        or replay_failed
                        or (deadline is not None and clock() >= deadline)
                    )
                ):
                    if not processor.feeder.done() and processor.process.returncode is not None:
                        await asyncio.wait({processor.feeder}, timeout=0.5)
                    delivered = (
                        processor.feeder.done()
                        and not processor.feeder.cancelled()
                        and processor.feeder.exception() is None
                        and processor.feeder.result()
                    )
                    code = processor.process.returncode
                    if delivered and code == 0 and evidence is not None and not replay_failed:
                        if replay is not None:
                            try:
                                await asyncio.to_thread(replay.sync, final=True)
                            except (OSError, ValueError, ArithmeticError):
                                return evidence, True
                        if processor.timeline is not None:
                            await store.update(
                                ticket,
                                {
                                    "derived_timestamps": {
                                        "version": 3,
                                        "adjusted_tags": processor.timeline.adjusted,
                                        "rebased_epochs": processor.timeline.rebased_epochs,
                                        "duplicate_groups": processor.timeline.duplicate_groups,
                                        "duplicate_tags": processor.timeline.duplicate_tags,
                                    }
                                },
                            )
                        return evidence, False
                    if code is not None:
                        await asyncio.gather(processor.diagnostics, return_exceptions=True)
                    category = ffmpeg_failure_code(
                        bytes(processor.stderr), code or 0, early_exit=not delivered
                    )
                    if category == "STORAGE":
                        raise StoragePressure("FFmpeg 本地输出空间不足")
                    if category == "OUTPUT_PERMISSION":
                        raise RecorderProcessFailed(
                            "FFmpeg 本地输出不可用", exit_code=code, category=category
                        )
                    await processor.close()
                    processor = None
                    if replay is not None:
                        with suppress(OSError):
                            await asyncio.to_thread(replay.close)
                        replay = None
                    validation_pending = True
                    await store.update(
                        ticket,
                        {
                            "media_validation_state": "PENDING",
                            "ffmpeg_exit_code": code,
                            "ffmpeg_error_code": category,
                            "recoverable_failure": "RecorderProcessFailed",
                        },
                    )
                    next_start = clock() + min(5, attempt + 1)
                if processor is None:
                    if evidence is not None:
                        return evidence, True
                    if not replay_failed and attempt < RESTART_LIMIT and clock() >= next_start:
                        if ever_started and shutil.disk_usage(folder).free < (
                            policy.reserve_bytes + REPLAY_MARGIN + 2 * journal.size
                        ):
                            # 只允许有足够空间回放旧前缀。回放不能挤占后续原始输入的空间。
                            replay_failed = True
                            continue
                        attempt += 1
                        try:
                            replay = (
                                await asyncio.to_thread(OnlineReplay, index)
                                if ever_started
                                else None
                            )
                            processor = await Processor.start(
                                replay.staging if replay else folder, fds, journal
                            )
                            ever_started = True
                            await store.update(
                                ticket,
                                {
                                    **await asyncio.to_thread(
                                        _identity, processor.process.pid, folder.name
                                    ),
                                    "processor_restart_count": attempt,
                                },
                            )
                        except OSError as exc:
                            if replay is not None:
                                with suppress(OSError):
                                    await asyncio.to_thread(replay.close)
                                replay = None
                            if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EPERM):
                                raise
                            next_start = clock() + min(5, attempt + 1)
                        except ValueError:
                            replay_failed = True
                if clock() >= heartbeat or pending is not None:
                    saved, pending = pending, None
                    await store.update(
                        ticket,
                        {
                            "media_started": journal.size > 13,
                            "input_first_media_at": journal.first_media_at.isoformat()
                            if journal.first_media_at
                            else None,
                            "input_last_media_at": journal.last_media_at.isoformat()
                            if journal.last_media_at
                            else None,
                            "input_elapsed_ms": journal.timeline.elapsed_ms
                            if journal.timeline is not None
                            else None,
                            **({"input_checkpoint": saved} if saved else {}),
                        },
                    )
                    heartbeat = clock() + 5
                if (
                    processor is not None
                    and evidence is None
                    and not replay_failed
                    and check is None
                    and clock() >= next_check
                ):
                    check = asyncio.create_task(asyncio.to_thread(publish_chunk))
                await asyncio.sleep(0.25)
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            if processor is not None:
                await processor.close()
            if check is not None:
                await asyncio.gather(check, return_exceptions=True)
            if replay is not None:
                with suppress(OSError):
                    await asyncio.to_thread(replay.close)
            if pending is not None:
                with suppress(LeaseConflict):
                    await store.update(ticket, {"input_checkpoint": pending})
