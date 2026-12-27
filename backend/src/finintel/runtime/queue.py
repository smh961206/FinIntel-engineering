"""Transactional outbox dispatcher over Procrastinate 3.12.0."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from procrastinate import App, exceptions
from sqlalchemy import ColumnElement, Text, cast, column, func, literal_column, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Outbox, Task
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.queue import create_queue_app

RUNTIME_JOB_NAME = "finintel.runtime.execute"


class QueueGateway(Protocol):
    async def defer(
        self,
        *,
        task_id: uuid.UUID,
        dispatch_generation: int,
        queue: str,
        priority: int,
    ) -> QueueDeferResult: ...

    def live_dispatch_clause(self, *, stalled_seconds: float) -> ColumnElement[bool]: ...


class ProcrastinateGateway:
    """Only this adapter is allowed to interpret Procrastinate tables."""

    def __init__(
        self,
        database_url: str,
        *,
        app: App | None = None,
    ) -> None:
        self._app = app or create_queue_app(database_url)

    @property
    def app(self) -> App:
        return self._app

    async def defer(
        self,
        *,
        task_id: uuid.UUID,
        dispatch_generation: int,
        queue: str,
        priority: int,
    ) -> QueueDeferResult:
        queueing_lock = f"task:{task_id}:{dispatch_generation}"
        async with self._app.open_async():
            deferrer = self._app.configure_task(
                RUNTIME_JOB_NAME,
                queue=queue,
                priority=priority,
                queueing_lock=queueing_lock,
            )
            try:
                return QueueDeferResult(
                    job_id=await deferrer.defer_async(
                        task_id=str(task_id),
                        dispatch_generation=dispatch_generation,
                    ),
                    already_enqueued=False,
                )
            except exceptions.AlreadyEnqueued:
                jobs = list(
                    await self._app.job_manager.list_jobs_async(queueing_lock=queueing_lock)
                )
                live = [job for job in jobs if job.status in {"todo", "doing"}]
                if not live or live[-1].id is None:
                    raise
                return QueueDeferResult(job_id=live[-1].id, already_enqueued=True)

    def live_dispatch_clause(self, *, stalled_seconds: float) -> ColumnElement[bool]:
        """只在业务 PG 会话中读取同代派发，不开关常驻 Worker 的共享连接池。

        分开查询以匹配 3.12.0 的 todo 和 doing 部分索引。旧 doing 可与
        新 todo 并存。队列心跳只证明派发存活，不能撤销业务 Attempt。
        """
        jobs = table(
            "procrastinate_jobs",
            column("queueing_lock"),
            column("status"),
            column("worker_id"),
            schema="procrastinate",
        )
        workers = table(
            "procrastinate_workers", column("id"), column("last_heartbeat"), schema="procrastinate"
        )
        lock = "task:" + cast(Task.id, Text) + ":" + cast(Task.dispatch_generation, Text)
        todo = (
            select(1)
            .select_from(jobs)
            .where(jobs.c.queueing_lock == lock, jobs.c.status == literal_column("'todo'"))
            .correlate(Task)
        )
        doing = (
            select(1)
            .select_from(jobs.join(workers, jobs.c.worker_id == workers.c.id))
            .where(
                jobs.c.queueing_lock == lock,
                jobs.c.status == literal_column("'doing'"),
                workers.c.last_heartbeat
                >= func.statement_timestamp()
                - func.make_interval(0, 0, 0, 0, 0, 0, stalled_seconds),
            )
            .correlate(Task)
        )
        return todo.exists() | doing.exists()


@dataclass(frozen=True, slots=True)
class QueueDeferResult:
    job_id: int
    already_enqueued: bool


@dataclass(frozen=True, slots=True)
class DispatchReport:
    claimed: int = 0
    published: int = 0
    already_enqueued: int = 0
    stale: int = 0
    failed: int = 0

    def combine(self, other: DispatchReport) -> DispatchReport:
        return DispatchReport(
            claimed=self.claimed + other.claimed,
            published=self.published + other.published,
            already_enqueued=self.already_enqueued + other.already_enqueued,
            stale=self.stale + other.stale,
            failed=self.failed + other.failed,
        )


class OutboxDispatcher:
    """T2/T3 dispatcher.

    T2 commits a short outbox lease.  Queue I/O happens without a database
    transaction.  T3 acknowledges only the original lease token, so a crashed
    dispatcher is safely retried.
    """

    def __init__(
        self,
        database: Database,
        gateway: QueueGateway,
        *,
        lease_seconds: float = 30.0,
        before_defer: Callable[[uuid.UUID], Awaitable[None]] | None = None,
        after_defer: Callable[[uuid.UUID, int], Awaitable[None]] | None = None,
    ) -> None:
        self.database = database
        self.gateway = gateway
        self.lease_seconds = lease_seconds
        self.before_defer = before_defer
        self.after_defer = after_defer

    async def dispatch_once(self, *, limit: int = 50) -> DispatchReport:
        claims = await self._claim(limit=limit)
        report = DispatchReport(claimed=len(claims))
        for claim in claims:
            if self.before_defer is not None:
                await self.before_defer(claim.outbox_id)
            result = await self._dispatch_claim(claim)
            report = report.combine(result)
        return report

    async def _claim(self, *, limit: int) -> list[OutboxClaim]:
        if not 1 <= limit <= 500:
            raise ValueError("outbox batch size must be between 1 and 500")
        async with UnitOfWork(self.database.session_factory) as uow:
            rows = (
                (
                    await uow.session.execute(
                        select(Outbox)
                        .where(
                            Outbox.published_at.is_(None),
                            Outbox.available_at <= func.clock_timestamp(),
                            (Outbox.lease_until.is_(None))
                            | (Outbox.lease_until < func.clock_timestamp()),
                        )
                        .order_by(Outbox.available_at, Outbox.id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            claims: list[OutboxClaim] = []
            for row in rows:
                token = uuid.uuid4()
                row.lease_token = token
                await uow.session.execute(
                    text(
                        """
                        UPDATE finintel.outbox
                        SET lease_until = clock_timestamp()
                            + (:lease_seconds * interval '1 second')
                        WHERE id = :id
                        """
                    ),
                    {"id": row.id, "lease_seconds": self.lease_seconds},
                )
                row.attempts += 1
                claims.append(
                    OutboxClaim(
                        outbox_id=row.id,
                        lease_token=token,
                        payload=dict(row.payload),
                    )
                )
            await uow.commit()
            return claims

    async def _dispatch_claim(self, claim: OutboxClaim) -> DispatchReport:
        task_id_raw = claim.payload.get("task_id")
        generation_raw = claim.payload.get("dispatch_generation")
        if isinstance(task_id_raw, uuid.UUID):
            task_id = task_id_raw
        elif isinstance(task_id_raw, str):
            try:
                task_id = uuid.UUID(task_id_raw)
            except ValueError:
                await self._retire_invalid(claim)
                return DispatchReport(stale=1)
        else:
            await self._retire_invalid(claim)
            return DispatchReport(stale=1)
        if not isinstance(generation_raw, int):
            await self._retire_invalid(claim)
            return DispatchReport(stale=1)

        async with UnitOfWork(self.database.session_factory) as uow:
            task = await uow.session.scalar(select(Task).where(Task.id == task_id))
            if task is None or task.state != "QUEUED" or task.dispatch_generation != generation_raw:
                await self._mark_published(uow.session, claim)
                await uow.commit()
                return DispatchReport(stale=1)
            queue = task.input_manifest.get("runtime_queue")
            if not isinstance(queue, str) or not queue:
                await uow.rollback()
                return DispatchReport(failed=1)
            priority = task.priority

        already_enqueued = False
        try:
            deferred = await self.gateway.defer(
                task_id=task_id,
                dispatch_generation=generation_raw,
                queue=queue,
                priority=priority,
            )
            job_id = deferred.job_id
            already_enqueued = deferred.already_enqueued
        except Exception:
            return DispatchReport(failed=1)

        if self.after_defer is not None:
            await self.after_defer(task_id, job_id)

        async with UnitOfWork(self.database.session_factory) as uow:
            marked = await self._mark_published(uow.session, claim)
            await uow.commit()
        if not marked:
            return DispatchReport(stale=1)
        return (
            DispatchReport(already_enqueued=1) if already_enqueued else DispatchReport(published=1)
        )

    async def _mark_published(self, session: AsyncSession, claim: OutboxClaim) -> bool:
        task_id = await session.scalar(
            text(
                """
                UPDATE finintel.outbox
                SET published_at = clock_timestamp()
                WHERE id = :id
                  AND published_at IS NULL
                  AND lease_token = :lease_token
                RETURNING id
                """
            ),
            {"id": claim.outbox_id, "lease_token": claim.lease_token},
        )
        return task_id is not None

    async def _retire_invalid(self, claim: OutboxClaim) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            await self._mark_published(uow.session, claim)
            await uow.commit()


@dataclass(frozen=True, slots=True)
class OutboxClaim:
    outbox_id: uuid.UUID
    lease_token: uuid.UUID
    payload: dict[str, object]


__all__ = [
    "RUNTIME_JOB_NAME",
    "DispatchReport",
    "OutboxDispatcher",
    "ProcrastinateGateway",
    "QueueDeferResult",
    "QueueGateway",
]
