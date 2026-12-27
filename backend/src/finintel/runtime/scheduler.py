"""Short-transaction scheduler and outbox dispatcher process."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from contextlib import suppress
from pathlib import Path

from psycopg import AsyncConnection

from finintel.db.notifications import MEDIA_CLEANUP_CHANNEL, OUTBOX_READY_CHANNEL
from finintel.db.session import Database, DatabaseSettings
from finintel.heartbeat import count_activity, measure_activity
from finintel.live_media_cleanup import CleanupChecks, resume_live_media_cleanup
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker import async_to_sync_dsn
from finintel.runtime.worker_catchup import SchedulerRuntime

logger = logging.getLogger(__name__)
MAX_IDLE_POLL_SECONDS = 5.0
CLEANUP_RETRY_SECONDS = 30.0


def next_poll_delay(
    poll_seconds: float,
    *,
    idle_ticks: int,
    max_idle_seconds: float = MAX_IDLE_POLL_SECONDS,
) -> float:
    """空闲时指数退避，发现任何工作时立即回到基础轮询间隔。"""
    if idle_ticks <= 0:
        return poll_seconds
    maximum = max(poll_seconds, max_idle_seconds)
    exponent = min(idle_ticks - 1, 8)
    return min(maximum, poll_seconds * float(1 << exponent))


async def wait_for_scheduler_wakeup(
    *,
    wake: asyncio.Event,
    stop: asyncio.Event,
    delay: float,
) -> None:
    """等待新 Outbox 通知、停止信号或兜底超时中的任意一个。"""
    if wake.is_set() or stop.is_set():
        return
    waiters = {
        asyncio.create_task(wake.wait()),
        asyncio.create_task(stop.wait()),
    }
    try:
        await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)


async def listen_outbox_notifications(
    dsn: str, wake: asyncio.Event, cleanup: asyncio.Event
) -> None:
    """复用监听连接，两个通道独立唤醒，各自保留断线补扫。"""
    retry_seconds = 1.0
    while True:
        try:
            async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
                await connection.execute(f"LISTEN {OUTBOX_READY_CHANNEL}")
                await connection.execute(f"LISTEN {MEDIA_CLEANUP_CHANNEL}")
                retry_seconds = 1.0
                async for notification in connection.notifies():
                    if notification.channel == MEDIA_CLEANUP_CHANNEL:
                        count_activity("cleanup.signals")
                        cleanup.set()
                    elif notification.channel == OUTBOX_READY_CHANNEL:
                        count_activity("scheduler.signals")
                        wake.set()
            raise ConnectionError("调度通知连接已断开")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Outbox 通知监听不可用 error=%s", type(exc).__name__)
            await asyncio.sleep(retry_seconds)
            retry_seconds = min(30.0, retry_seconds * 2)


async def run_media_cleanup_loop(
    database: Database, media_root: Path, wake: asyncio.Event, stop: asyncio.Event
) -> None:
    """串行恢复清理。先清信号再取快照，处理期间新到的通知会触发下一轮。"""
    checked: CleanupChecks = {}
    while not stop.is_set():
        wake.clear()
        try:
            with measure_activity("cleanup"):
                finished = await resume_live_media_cleanup(database, media_root, checked=checked)
                count_activity("cleanup.blobs", finished)
        except Exception as exc:
            logger.warning("媒体清理补扫失败 error=%s", type(exc).__name__)
        await wait_for_scheduler_wakeup(wake=wake, stop=stop, delay=CLEANUP_RETRY_SECONDS)


async def scheduler_tick(
    *,
    runtime: TaskRuntime,
    dispatcher: OutboxDispatcher,
) -> tuple[int, int]:
    with measure_activity("scheduler"):
        released = await runtime.release_waiting_tasks()
        dispatched = await dispatcher.dispatch_once()
        count_activity("scheduler.released", released)
        count_activity("scheduler.published", dispatched.published)
        if not (released or dispatched.published):
            count_activity("scheduler.idle")
    return released, dispatched.published


async def run_scheduler_loop(
    *,
    runtime: TaskRuntime,
    dispatcher: OutboxDispatcher,
    media_root: Path,
    stop: asyncio.Event,
    outbox_dsn: str,
    poll_seconds: float,
    once: bool = False,
) -> int:
    """运行调度循环；通知连接只负责唤醒，固定退避轮询负责最终兜底。"""
    if once:
        await scheduler_tick(runtime=runtime, dispatcher=dispatcher)
        await resume_live_media_cleanup(runtime.database, media_root)
        return 0
    wake = asyncio.Event()
    cleanup_wake = asyncio.Event()
    cleanup = asyncio.create_task(
        run_media_cleanup_loop(runtime.database, media_root, cleanup_wake, stop),
        name="live-media-cleanup",
    )
    listener = asyncio.create_task(
        listen_outbox_notifications(outbox_dsn, wake, cleanup_wake),
        name="outbox-notifications",
    )
    idle_ticks = 0
    try:
        while not stop.is_set():
            wake.clear()
            released, published = await scheduler_tick(runtime=runtime, dispatcher=dispatcher)
            idle_ticks = 0 if released or published else idle_ticks + 1
            await wait_for_scheduler_wakeup(
                wake=wake,
                stop=stop,
                delay=next_poll_delay(poll_seconds, idle_ticks=idle_ticks),
            )
        return 0
    finally:
        stop.set()
        listener.cancel()
        with suppress(asyncio.CancelledError):
            await listener
        await cleanup


async def run_scheduler(*, once: bool) -> int:
    async_dsn = os.environ.get("FININTEL_DATABASE_URL")
    if async_dsn is None:
        raise RuntimeError("FININTEL_DATABASE_URL is required")
    config = load_runtime_config()
    database = Database(DatabaseSettings(dsn=async_dsn))
    runtime = SchedulerRuntime(
        database,
        limits=config.queues.limits,
        config=config,
    )
    outbox_dsn = async_to_sync_dsn(async_dsn)
    gateway = ProcrastinateGateway(outbox_dsn)
    dispatcher = OutboxDispatcher(database, gateway)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for event in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(event, stop.set)
    try:
        return await run_scheduler_loop(
            runtime=runtime,
            dispatcher=dispatcher,
            media_root=Path(os.environ.get("FININTEL_MEDIA_DIR", "/data/media")),
            stop=stop,
            outbox_dsn=outbox_dsn,
            poll_seconds=config.queues.limits.outbox_poll_seconds,
            once=once,
        )
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinIntel task scheduler/outbox dispatcher")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    return asyncio.run(run_scheduler(once=args.once))


__all__ = [
    "MAX_IDLE_POLL_SECONDS",
    "listen_outbox_notifications",
    "main",
    "next_poll_delay",
    "run_scheduler",
    "run_scheduler_loop",
    "scheduler_tick",
    "wait_for_scheduler_wakeup",
]


if __name__ == "__main__":
    raise SystemExit(main())
