"""Procrastinate worker and fake business task executor."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from procrastinate import App, JobContext
from sqlalchemy.exc import DBAPIError

from finintel.auth.platform_sessions import SessionBlocked
from finintel.db.local_retry import TextInFlight, local_transaction
from finintel.db.session import Database, DatabaseSettings
from finintel.queue import create_queue_app
from finintel.runtime.config import RuntimeConfig, RuntimeLimits, load_runtime_config
from finintel.runtime.errors import RuntimeErrorBase, TaskSuperseded
from finintel.runtime.queue import RUNTIME_JOB_NAME
from finintel.runtime.service import (
    ClaimedAttempt,
    ClaimRejected,
    ResultPublisher,
    TaskRuntime,
)
from finintel.runtime.states import TaskControl, TaskState

DEFAULT_FETCH_POLLING_INTERVAL = 1.0


def fetch_poll_interval(queues: list[str]) -> float:
    """两个入口均使用 LISTEN。只放宽独占批处理队列的断线兜底。"""
    return 5.0 if set(queues) == {"batch_analysis"} else DEFAULT_FETCH_POLLING_INTERVAL


def _publication_reason(error: Exception) -> str:
    if isinstance(error, TextInFlight):
        return "PUBLISH_TEXT_PENDING"
    if isinstance(error, DBAPIError):
        return {"40P01": "PUBLISH_DEADLOCK", "40001": "PUBLISH_BUSY", "55P03": "PUBLISH_BUSY"}.get(
            str(getattr(error.orig, "sqlstate", "")), "数据库发布异常，需核对事务结果"
        )
    text = str(error).strip()
    if text and "/" not in text and "SELECT" not in text.upper() and len(text) <= 180:
        return f"{type(error).__name__}: {text}"
    return type(error).__name__


class LeaseRevoked(RuntimeErrorBase):
    code = "LEASE_REVOKED"


class WorkerExecutionError(RuntimeErrorBase):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool,
        side_effect_state: str,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.side_effect_state = side_effect_state
        self.retry_after_seconds = retry_after_seconds


class LeaseGuard:
    """Background heartbeat that revokes further local work when authority is lost."""

    def __init__(
        self,
        runtime: TaskRuntime,
        claim: ClaimedAttempt,
        *,
        heartbeat_seconds: float,
        lease_seconds: float,
    ) -> None:
        self.runtime = runtime
        self.claim = claim
        self.heartbeat_seconds = heartbeat_seconds
        self.lease_seconds = lease_seconds
        self.revoked = asyncio.Event()
        self.control = TaskControl.NONE
        self.reason = "ok"
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._confirmed_at = 0.0

    async def __aenter__(self) -> LeaseGuard:
        self._confirmed_at = asyncio.get_running_loop().time()
        self._task = asyncio.create_task(self._heartbeat_loop())
        return self

    async def __aexit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: Any,
    ) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def check(self) -> None:
        if self.revoked.is_set():
            raise LeaseRevoked(self.reason)

    async def _wait_or_stop(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=max(0.0, seconds))
            return True
        except TimeoutError:
            return False

    async def _heartbeat_loop(self) -> None:
        loop = asyncio.get_running_loop()
        # 单次连接池抖动不代表数据库中的租约已失效。最后一次成功心跳后的租约窗口
        # 仍留有安全余量时继续重试；只有确认失效或窗口耗尽才撤销本地执行权。
        margin = min(max(self.heartbeat_seconds, 0.05), self.lease_seconds / 3)
        usable_seconds = max(0.001, self.lease_seconds - margin)
        while not self._stop.is_set():
            elapsed = loop.time() - self._confirmed_at
            remaining = usable_seconds - elapsed
            if remaining <= 0:
                self.control = TaskControl.NONE
                self.reason = "heartbeat_unavailable"
                self.revoked.set()
                return
            try:
                result = await asyncio.wait_for(
                    self.runtime.heartbeat(
                        self.claim,
                        lease_seconds=self.lease_seconds,
                    ),
                    timeout=min(max(self.heartbeat_seconds, 1.0), remaining),
                )
            except Exception:
                if self._stop.is_set():
                    return
                self.reason = "heartbeat_retrying"
                retry = max(0.01, min(self.heartbeat_seconds, 1.0))
                if await self._wait_or_stop(retry):
                    return
                continue
            if self._stop.is_set():
                return
            if not result.valid:
                self.control = result.control
                self.reason = result.reason
                self.revoked.set()
                return
            self._confirmed_at = loop.time()
            self.control = TaskControl.NONE
            self.reason = "ok"
            wait = min(self.heartbeat_seconds, max(0.001, usable_seconds - 0.001))
            if await self._wait_or_stop(wait):
                return


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    claim: ClaimedAttempt
    task_kind: str
    manifest: dict[str, object]
    lease: LeaseGuard
    runtime: TaskRuntime


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    state: TaskState
    result_manifest: dict[str, object]
    publish: ResultPublisher | None = None


class TaskHandler(Protocol):
    async def execute(self, context: ExecutionContext) -> ExecutionOutcome: ...


class FakeTaskHandler:
    """Deterministic task used for runtime tests and local fake mode."""

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        manifest = context.manifest
        raw_work_ms = manifest.get("fake_work_ms", 100)
        raw_step_count = manifest.get("fake_steps", 1)
        work_ms = max(0, int(raw_work_ms)) if isinstance(raw_work_ms, int | str) else 100
        step_count = max(1, int(raw_step_count)) if isinstance(raw_step_count, int | str) else 1
        mode = str(manifest.get("fake_mode", "success"))
        external = bool(manifest.get("external_side_effects", False))

        step_delay = work_ms / step_count / 1000
        for step in range(1, step_count + 1):
            context.lease.check()
            await _sleep_unless_revoked(step_delay, context.lease)
            context.lease.check()
            if step < step_count:
                await context.runtime.report_progress(
                    context.claim,
                    step / step_count,
                )

        if mode == "transient_failure":
            raise WorkerExecutionError(
                "TRANSIENT_FAILURE",
                "synthetic transient failure before external request",
                retryable=True,
                side_effect_state="not_sent",
            )
        if mode == "terminal_failure":
            raise WorkerExecutionError(
                "TERMINAL_FAILURE",
                "synthetic terminal failure",
                retryable=False,
                side_effect_state="none",
            )
        if mode == "unknown_side_effect":
            if not external:
                raise ValueError("unknown_side_effect mode requires external_side_effects=true")
            await context.runtime.record_side_effect_state(context.claim, "unknown")
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_RESULT",
                "synthetic lost external response",
                retryable=True,
                side_effect_state="unknown",
            )
        if mode == "partial_success":
            return ExecutionOutcome(
                state=TaskState.PARTIAL_SUCCESS,
                result_manifest={
                    "fake": True,
                    "attempt_no": context.claim.attempt_no,
                    "missing_inputs": ["synthetic_optional_input"],
                    "result_version_ids": [],
                },
            )
        return ExecutionOutcome(
            state=TaskState.SUCCESS,
            result_manifest={
                "fake": True,
                "attempt_no": context.claim.attempt_no,
                "result_version_ids": [],
            },
        )


class TaskWorker:
    def __init__(
        self,
        runtime: TaskRuntime,
        *,
        limits: RuntimeLimits,
        handlers: dict[str, TaskHandler] | None = None,
        heartbeat_seconds: float | None = None,
    ) -> None:
        self.runtime = runtime
        self.limits = limits
        self.handlers: dict[str, TaskHandler] = {
            "fake": FakeTaskHandler(),
            **(handlers or {}),
        }
        self.heartbeat_seconds = min(
            heartbeat_seconds or limits.heartbeat_seconds,
            limits.lease_timeout_seconds / 3,
        )

    async def execute(
        self,
        *,
        task_id: uuid.UUID,
        dispatch_generation: int,
        worker_id: str,
    ) -> str:
        claim = await self.runtime.claim(
            task_id=task_id,
            dispatch_generation=dispatch_generation,
            worker_id=worker_id,
        )
        if isinstance(claim, ClaimRejected):
            return f"noop:{claim.reason}"

        task_view = await self.runtime.get_task(task_id)
        handler_name = str(claim.input_manifest.get("runtime_handler", "fake"))
        handler = self.handlers.get(handler_name)
        if handler is None:
            await self.runtime.fail_attempt(
                claim,
                code="HANDLER_NOT_FOUND",
                reason=f"no task handler registered for {handler_name}",
                retryable=False,
                side_effect_state="none",
            )
            return "failed:handler_not_found"

        guard = LeaseGuard(
            self.runtime,
            claim,
            heartbeat_seconds=self.heartbeat_seconds,
            lease_seconds=self.limits.lease_timeout_seconds,
        )
        async with guard:
            context = ExecutionContext(
                claim=claim,
                task_kind=task_view.task.kind,
                manifest=claim.input_manifest,
                lease=guard,
                runtime=self.runtime,
            )
            try:
                outcome = await handler.execute(context)
            except SessionBlocked as error:
                # 只允许平台会话层提供的明确授权缺失自动恢复。权限拒绝不能靠重登放行。
                waiting: dict[str, object] = {"wait_reason": "platform_authorization_required"}
                if error.platform and (error.requires_scan or str(error) in ("UNKNOWN", "STALE")):
                    waiting["auth_platform"] = error.platform
                outcome = ExecutionOutcome(state=TaskState.WAITING_AUTH, result_manifest=waiting)
            except LeaseRevoked:
                return await self._finish_revoked(claim)
            except TaskSuperseded as error:
                try:
                    cancelled = await self.runtime.cancel_superseded(
                        claim,
                        reason=str(error),
                        side_effect_state="confirmed" if error.confirmed else "none",
                    )
                except RuntimeErrorBase:
                    return await self._finish_revoked(claim)
                return f"cancelled:{cancelled.task.state}"
            except WorkerExecutionError as error:
                if guard.revoked.is_set():
                    return await self._finish_revoked(claim)
                await self.runtime.fail_attempt(
                    claim,
                    code=error.code,
                    reason=str(error),
                    retryable=error.retryable,
                    side_effect_state=error.side_effect_state,
                    retry_after_seconds=error.retry_after_seconds,
                )
                return f"failed:{error.code}"
            except RuntimeErrorBase:
                return await self._finish_revoked(claim)
            except Exception as error:
                side_effect_state = (
                    "unknown"
                    if bool(claim.input_manifest.get("external_side_effects", False))
                    else "none"
                )
                try:
                    await self.runtime.fail_attempt(
                        claim,
                        code="EXECUTION_EXCEPTION",
                        reason=type(error).__name__
                        if isinstance(error, DBAPIError)
                        else f"{type(error).__name__}: {error}",
                        retryable=False,
                        side_effect_state=side_effect_state,
                    )
                except RuntimeErrorBase:
                    return await self._finish_revoked(claim)
                return "failed:execution_exception"

            if guard.revoked.is_set():
                return await self._finish_revoked(claim)
            if outcome.state in {TaskState.WAITING_BUDGET, TaskState.WAITING_AUTH}:
                reason = str(
                    outcome.result_manifest.get(
                        "wait_reason",
                        outcome.state.value.lower(),
                    )
                )
                deferred = await self.runtime.defer_attempt(
                    claim,
                    state=outcome.state,
                    reason=reason,
                    result_manifest=outcome.result_manifest,
                )
                return f"deferred:{deferred.task.state}"
            try:

                async def publish_once() -> Any:
                    if guard.revoked.is_set():
                        raise LeaseRevoked("发布租约已失效")
                    return await self.runtime.complete_attempt(
                        claim,
                        outcome_state=outcome.state,
                        publish=outcome.publish,
                        result_manifest=outcome.result_manifest,
                    )

                # 不重新运行 handler。仅下列纯数据库发布者可在新事务内复核后提交。
                if outcome.publish and handler_name in {
                    "live.analysis",
                    "transcript.reading_layout",
                    "live_correct_real",
                }:
                    completed = await local_transaction(publish_once)()
                else:
                    completed = await publish_once()
            except TaskSuperseded as error:
                # 发布事务已回滚；模型已经返回并结算时仍须如实标记 confirmed。
                effect = outcome.result_manifest.get("side_effect_state")
                if not isinstance(effect, str):
                    return "stale_result_rejected"
                try:
                    cancelled = await self.runtime.cancel_superseded(
                        claim,
                        reason=str(error),
                        side_effect_state=effect,
                    )
                except RuntimeErrorBase:
                    return await self._finish_revoked(claim)
                return f"cancelled:{cancelled.task.state}"
            except RuntimeErrorBase:
                return "stale_result_rejected"
            except Exception as error:
                if outcome.publish is None:
                    raise
                # 发布事务已经回滚。异常内容可能携带数据库参数，禁止写入任务。
                try:
                    await self.runtime.fail_attempt(
                        claim,
                        code="PUBLICATION_FAILED",
                        reason=_publication_reason(error),
                        retryable=False,
                        # 发布事务在模型及宿主校验完成之后执行。到达这里说明所有外部
                        # 调用已有明确回执和账本，本地写入失败不能倒推成供应商结果未知。
                        side_effect_state=(
                            "confirmed"
                            if claim.input_manifest.get("external_side_effects")
                            else "none"
                        ),
                    )
                except RuntimeErrorBase:
                    return await self._finish_revoked(claim)
                return "failed:publication_failed"
            return f"completed:{completed.task.state}"

    async def _finish_revoked(self, claim: ClaimedAttempt) -> str:
        try:
            finished = await self.runtime.finish_paused_or_cancelled(claim)
        except RuntimeErrorBase:
            return "stale_result_rejected"
        if finished is None:
            return "stale_result_rejected"
        return f"revoked:{finished.task.state}"


async def _sleep_unless_revoked(seconds: float, guard: LeaseGuard) -> None:
    if seconds <= 0:
        return
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        guard.check()
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(0.05, remaining))


@dataclass(slots=True)
class RuntimeWorkerApp:
    app: App
    database: Database
    runtime: TaskRuntime
    task_worker: TaskWorker
    owns_database: bool = True

    def run(
        self,
        *,
        queues: list[str],
        concurrency: int,
        name: str,
        wait: bool,
        heartbeat_seconds: float = 10.0,
    ) -> None:
        async def run_async() -> None:
            try:
                async with self.app.open_async():
                    await self.app.run_worker_async(
                        queues=queues,
                        concurrency=concurrency,
                        name=name,
                        wait=wait,
                        listen_notify=True,
                        fetch_job_polling_interval=fetch_poll_interval(queues),
                        update_heartbeat_interval=heartbeat_seconds,
                        stalled_worker_timeout=max(3.0, heartbeat_seconds * 3),
                        install_signal_handlers=True,
                        delete_jobs="never",
                    )
            finally:
                if self.owns_database:
                    await self.database.dispose()

        asyncio.run(run_async())


def build_runtime_worker(
    *,
    database: Database,
    queue_database_url: str,
    config: RuntimeConfig,
    handlers: dict[str, TaskHandler] | None = None,
    heartbeat_seconds: float | None = None,
    owns_database: bool = False,
) -> RuntimeWorkerApp:
    runtime = TaskRuntime(
        database,
        limits=config.queues.limits,
        config=config,
    )
    task_worker = TaskWorker(
        runtime,
        limits=config.queues.limits,
        handlers=handlers,
        heartbeat_seconds=heartbeat_seconds,
    )
    queue_app = create_queue_app(queue_database_url)

    @queue_app.task(
        name=RUNTIME_JOB_NAME,
        queue="batch_analysis",
        pass_context=True,
    )
    async def execute_job(
        context: JobContext,
        *,
        task_id: str,
        dispatch_generation: int,
    ) -> str:
        return await task_worker.execute(
            task_id=uuid.UUID(task_id),
            dispatch_generation=dispatch_generation,
            worker_id=context.worker_name or "worker",
        )

    return RuntimeWorkerApp(
        app=queue_app,
        database=database,
        runtime=runtime,
        task_worker=task_worker,
        owns_database=owns_database,
    )


def create_runtime_worker(
    *,
    async_database_url: str,
    queue_database_url: str,
    config: RuntimeConfig,
    handlers: dict[str, TaskHandler] | None = None,
    heartbeat_seconds: float | None = None,
) -> RuntimeWorkerApp:
    database = Database(DatabaseSettings(dsn=async_database_url))
    return build_runtime_worker(
        database=database,
        queue_database_url=queue_database_url,
        config=config,
        handlers=handlers,
        heartbeat_seconds=heartbeat_seconds,
        owns_database=True,
    )


def async_to_sync_dsn(dsn: str) -> str:
    if not dsn.startswith("postgresql+psycopg://"):
        raise ValueError("FININTEL_DATABASE_URL must use postgresql+psycopg")
    return dsn.replace("postgresql+psycopg://", "postgresql://", 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinIntel durable task worker")
    parser.add_argument("--name", default="worker")
    parser.add_argument("--queues", default=None, help="comma-separated logical queues")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--one-shot", action="store_true")
    parser.add_argument("--heartbeat-seconds", type=float, default=None)
    args = parser.parse_args(argv)

    async_dsn = os.environ.get("FININTEL_DATABASE_URL")
    if async_dsn is None:
        raise RuntimeError("FININTEL_DATABASE_URL is required")
    config = load_runtime_config()
    queues = (
        [item.strip() for item in args.queues.split(",") if item.strip()]
        if args.queues
        else list(config.queues.queues)
    )
    worker = create_runtime_worker(
        async_database_url=async_dsn,
        queue_database_url=async_to_sync_dsn(async_dsn),
        config=config,
        heartbeat_seconds=args.heartbeat_seconds,
    )
    worker.run(
        queues=queues,
        concurrency=args.concurrency,
        name=args.name,
        wait=not args.one_shot,
        heartbeat_seconds=(
            args.heartbeat_seconds
            or min(
                config.queues.limits.heartbeat_seconds,
                config.queues.limits.lease_timeout_seconds / 3,
            )
        ),
    )
    return 0


__all__ = [
    "DEFAULT_FETCH_POLLING_INTERVAL",
    "ExecutionContext",
    "ExecutionOutcome",
    "FakeTaskHandler",
    "LeaseGuard",
    "LeaseRevoked",
    "RuntimeWorkerApp",
    "TaskHandler",
    "TaskWorker",
    "WorkerExecutionError",
    "async_to_sync_dsn",
    "build_runtime_worker",
    "create_runtime_worker",
    "fetch_poll_interval",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
