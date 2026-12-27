"""本机授权通道的进程生命周期。显式选择受控出口或合成响应。"""

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID

from playwright.async_api import Browser, async_playwright

from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
)
from finintel.auth.bili_media import direct_capture
from finintel.auth.browser import BrowserAdapter, Intercept, ManualSource, browser_collector
from finintel.auth.channel import SOCKET, CollectorAuth
from finintel.auth.douyin_direct import DouyinDirect
from finintel.auth.egress import Resolver
from finintel.auth.handoff import VerificationStep
from finintel.collection.bili_next import NextBili
from finintel.collection.live_poll import LivePoll
from finintel.config.models import Role
from finintel.notice_inspection import observe_collector
from finintel.recording.automatic import AutoRecorder
from finintel.recording.bili_trial import BiliTrial
from finintel.recording.deferred_archive import watch_deferred
from finintel.recording.reconcile import watch_expired
from finintel.runtime.bootstrap import require_recovery_marker


@asynccontextmanager
async def authorization_service(
    *,
    resolve: Resolver | None,
    intercept: Intercept,
    socket: Path = SOCKET,
    offline_manual: ManualSource | None = None,
    monitor: bool = False,
    channel: Literal["chrome", "chromium"] = "chromium",
) -> AsyncIterator[tuple[CollectorAuth, Browser]]:
    runtime = await RuntimeContext.build(Role.COLLECTOR)
    try:
        revision = await runtime.schema_revision()
        tables = await runtime.business_table_count()
        if revision != CURRENT_MIGRATION_REVISION or tables != EXPECTED_BUSINESS_TABLES:
            raise RuntimeError("平台核验服务需要匹配的数据库版本")
        await require_recovery_marker(
            runtime.database, schema_revision=revision, business_tables=tables
        )
        async with async_playwright() as driver:
            browser = await driver.chromium.launch(
                channel=channel,
                chromium_sandbox=True,
                args=[
                    "--disable-quic",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            disconnected = asyncio.Event()
            browser.on("disconnected", lambda _: disconnected.set())

            async def watch_browser() -> None:
                await disconnected.wait()
                raise RuntimeError("授权浏览器已断开，停止平台核验服务")

            adapter: BrowserAdapter | None = None
            try:
                transport = os.getenv("FININTEL_DOUYIN_TRANSPORT", "direct").strip().lower()
                if transport not in {"direct", "browser"}:
                    raise ValueError("FININTEL_DOUYIN_TRANSPORT 只能为 direct 或 browser")
                douyin_direct = transport == "direct" and isinstance(intercept, Path)
                adapter = BrowserAdapter(
                    browser,
                    resolve=resolve,
                    intercept=intercept,
                    offline_manual=offline_manual,
                    douyin_direct=DouyinDirect(intercept)
                    if douyin_direct and isinstance(intercept, Path)
                    else None,
                )
                server = await browser_collector(
                    runtime,
                    adapter,
                    douyin_direct=douyin_direct,
                    bilibili_direct=monitor and isinstance(intercept, Path),
                )
                async with asyncio.TaskGroup() as group:
                    watcher = group.create_task(watch_browser())
                    try:
                        async with server.serve(socket):
                            workers = []
                            if monitor and isinstance(intercept, Path):
                                observations: asyncio.Queue[VerificationStep] = asyncio.Queue(64)
                                server.verification.observations = observations
                                workers.append(
                                    group.create_task(
                                        observe_collector(
                                            runtime.database,
                                            observations,
                                            automatic=runtime.settings.runtime.mode
                                            == "auto_record",
                                        )
                                    )
                                )
                                if runtime.settings.runtime.mode == "auto_record":
                                    workers.append(
                                        group.create_task(
                                            watch_deferred(
                                                runtime.database,
                                                runtime.settings.deployment.media_dir,
                                            )
                                        )
                                    )
                                    workers.append(
                                        group.create_task(
                                            watch_expired(
                                                runtime.database,
                                                runtime.settings.deployment.media_dir,
                                            )
                                        )
                                    )
                                for platform in ("bilibili", "douyin"):
                                    trial = None
                                    reservation = None
                                    if (
                                        runtime.settings.runtime.capture_enabled
                                        and platform == "bilibili"
                                        and (scope := os.getenv("BILI_TRIAL_SESSION"))
                                    ):
                                        direct = direct_capture(UUID(scope), os.environ)
                                        if anchor := os.getenv("BILI_NEXT_AFTER"):
                                            if not direct:
                                                raise ValueError("下一场必须单独指定持续录制范围")
                                            reservation = NextBili(
                                                UUID(anchor),
                                                UUID(scope),
                                                int(os.environ["BILI_NEXT_REVISION"]),
                                            )
                                        trial = BiliTrial(
                                            UUID(scope),
                                            runtime.database,
                                            server.sessions,
                                            adapter.play_status,
                                            runtime.settings.deployment.media_dir,
                                            intercept.with_name("bili.sock"),
                                            direct=direct,
                                            continue_from=UUID(prior)
                                            if (prior := os.getenv("BILI_CONTINUE_FROM"))
                                            else None,
                                            reviewed_run=UUID(reviewed)
                                            if (reviewed := os.getenv("BILI_REVIEWED_RUN"))
                                            else None,
                                            rejected_preflight=UUID(rejected)
                                            if (rejected := os.getenv("BILI_REJECTED_PREFLIGHT"))
                                            else None,
                                        )
                                    automatic = runtime.settings.runtime.mode == "auto_record"
                                    # 延续部署前已有的验收编号，不作为取流许可或录制筛选条件。
                                    if (
                                        automatic
                                        and platform == "bilibili"
                                        and (reserved := os.getenv("AUTO_RECORD_RESERVED_ID"))
                                    ):
                                        reservation = NextBili(
                                            UUID(os.environ["AUTO_RECORD_AFTER"]),
                                            UUID(reserved),
                                            int(os.environ["AUTO_RECORD_REVISION"]),
                                        )
                                    recorder = (
                                        AutoRecorder(
                                            runtime.database,
                                            server.sessions,
                                            adapter.play_status
                                            if platform == "bilibili"
                                            else adapter.douyin_enter,
                                            runtime.settings.deployment.media_dir,
                                            intercept.with_name(platform + ".sock"),
                                            platform,
                                            defer_archive=True,
                                            backup=adapter.play_backup
                                            if platform == "bilibili"
                                            else None,
                                            reflow=adapter.douyin_reflow
                                            if platform == "douyin"
                                            else None,
                                            restart_failed_run=UUID(failed)
                                            if platform == "bilibili"
                                            and (
                                                failed := os.getenv(
                                                    "AUTO_RECORD_RESTART_FAILED_RUN"
                                                )
                                            )
                                            else None,
                                            recover_interrupted_run=UUID(interrupted)
                                            if platform == "bilibili"
                                            and (
                                                interrupted := os.getenv(
                                                    "AUTO_RECORD_RECOVER_INTERRUPTED_RUN"
                                                )
                                            )
                                            else None,
                                            retry_precheck_run=UUID(retry)
                                            if platform == "bilibili"
                                            and (
                                                retry := os.getenv("AUTO_RECORD_RETRY_PRECHECK_RUN")
                                            )
                                            else None,
                                        )
                                        if automatic
                                        else None
                                    )
                                    poller = LivePoll(
                                        runtime.database,
                                        server.sessions,
                                        adapter,
                                        platform,
                                        on_live=recorder or trial,
                                        reservation=reservation,
                                        background=group
                                        if automatic or (trial and trial.continuous)
                                        else None,
                                    )
                                    if recorder is not None:
                                        recorder.recheck = poller.recheck_capture
                                        recorder.report_limit = poller.capture_limited
                                    workers.append(group.create_task(poller.run()))
                            try:
                                yield server, browser
                            finally:
                                for worker in workers:
                                    worker.cancel()
                    finally:
                        watcher.cancel()
            finally:
                await browser.close()
                if adapter is not None:
                    await adapter.drain_reads()
    finally:
        await runtime.close()


async def run_authorization(*, resolve: Resolver | None, intercept: Intercept) -> None:
    """容器收到退出信号时，先停止服务再关闭浏览器和数据库连接。"""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGTERM, signal.SIGINT)
    for sig in signals:
        loop.add_signal_handler(sig, stop.set)
    try:
        async with authorization_service(resolve=resolve, intercept=intercept, monitor=True):
            await stop.wait()
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)


if __name__ == "__main__":
    asyncio.run(run_authorization(resolve=None, intercept=Path("/run/finintel-egress/egress.sock")))
