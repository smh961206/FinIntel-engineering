"""Task control/query and SSE routers with injectable M0-03 security boundaries."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import AwareDatetime, BeforeValidator
from sqlalchemy import select

from finintel.db.models import DocumentVersion, TaskAttempt
from finintel.db.session import Database
from finintel.history import delete_record
from finintel.live_reprocess import LiveReprocessRequest, LiveReprocessResult, reprocess
from finintel.runtime.config import RuntimeConfig
from finintel.runtime.errors import IdempotencyConflict, InvalidTaskInput, RuntimeErrorBase
from finintel.runtime.events import (
    EventStreamStore,
    format_heartbeat,
    format_reset,
    format_sse_event,
)
from finintel.runtime.models import (
    Accepted,
    Ack,
    AttemptDTO,
    AttemptPage,
    CoverageGapDTO,
    Problem,
    PromptUsage,
    RerunRequest,
    SnapshotDTO,
    TaskDTO,
    TaskExceptionReview,
    TaskOutcomeDTO,
    TaskPage,
    TaskSort,
)
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.runtime.snapshot import SnapshotService, StorageSnapshot
from finintel.runtime.states import TaskState
from finintel.runtime.task_filters import BillingState, TaskFilters, TaskFocus, TaskPlatform
from finintel.runtime.task_issues import issue_code
from finintel.runtime.task_trace import read_task_trace
from finintel.runtime.trace_models import TaskTracePage, TraceSection
from finintel.transcription.failed_asr import retry_failed_asr

Dependency = Callable[..., Awaitable[Any]]
ConnectionValidator = Callable[[Request], Awaitable[bool]]


class TaskDetail(TaskDTO):
    delete_blocker: str | None
    outcome: TaskOutcomeDTO | None = None


async def _task_outcome(runtime: TaskRuntime, view: TaskView) -> TaskOutcomeDTO | None:
    """只读任务上下文已核对归属的不可变报告版本，不沿原始版本列表回查其他结果。"""
    task = view.task
    detail = view.context.result_detail if view.context else None
    if (
        task.kind not in ("live.summary", "live.partial_report")
        or task.state not in (TaskState.SUCCESS.value, TaskState.PARTIAL_SUCCESS.value)
        or detail is None
        or detail.version_id is None
    ):
        return None
    coverage = DocumentVersion.payload["coverage"]
    async with runtime.database.session() as db:
        row = (
            await db.execute(
                select(coverage["partial"], coverage["gaps"]).where(
                    DocumentVersion.id == detail.version_id
                )
            )
        ).one_or_none()
    if row is None or type(row[0]) is not bool:
        return None
    partial, gaps = row
    try:
        parsed = [
            CoverageGapDTO.model_validate(
                {key: item[key] for key in ("reason", "start_ms", "end_ms") if key in item}
            )
            for item in (gaps if partial and isinstance(gaps, list) else [])
            if isinstance(item, dict)
        ]
    except ValueError:
        return None
    return TaskOutcomeDTO(
        coverage_state="PARTIAL" if partial else "COMPLETE",
        coverage_gaps=parsed,
    )


def _parse_csv(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [part.strip() for part in value.split(",") if part.strip()]
    if not items:
        raise InvalidTaskInput("筛选条件不能为空。")
    return items


def _parse_task_states(value: str | None) -> list[TaskState] | None:
    items = _parse_csv(value)
    if items is None:
        return None
    try:
        return [TaskState(item) for item in items]
    except ValueError as error:
        raise InvalidTaskInput("任务状态筛选无效。") from error


def _parse_task_kinds(value: str | None) -> list[str] | None:
    items = _parse_csv(value)
    if items is None:
        return None
    if any(len(item) > 200 for item in items):
        raise InvalidTaskInput("任务类型筛选无效。")
    return items


def _iso_time(value: object) -> object:
    # Pydantic 默认把纯数字字符串解释为时间戳，任务查询只允许带时区的 ISO 日期时间。
    if not isinstance(value, str) or "T" not in value.upper():
        raise ValueError("请输入带时区的 ISO 日期时间。")
    return value


TaskTimestamp = Annotated[AwareDatetime, BeforeValidator(_iso_time)]


def build_task_router(
    runtime: TaskRuntime,
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["tasks"])
    auth = [Depends(require_session)]
    write_auth = [Depends(require_session), Depends(require_csrf)]

    @router.delete(
        "/tasks/{id}", operation_id="deleteTaskRecord", dependencies=write_auth, status_code=204
    )
    async def remove_task(
        id: uuid.UUID, if_match: Annotated[str, Header(alias="If-Match")]
    ) -> None:
        await delete_record(runtime.database, "task", id, if_match)

    @router.put(
        "/tasks/{id}/exception-review",
        operation_id="reviewTaskException",
        dependencies=write_auth,
        status_code=204,
    )
    async def set_task_review(
        id: uuid.UUID, body: TaskExceptionReview, if_match: Annotated[str, Header(alias="If-Match")]
    ) -> None:
        from finintel.runtime.exception_review import review_exception

        await review_exception(runtime.database, id, body.archived, if_match)

    @router.post(
        "/tasks/{id}/retry-failed-asr",
        response_model=Accepted,
        status_code=202,
        operation_id="retryFailedAsrTask",
        dependencies=write_auth,
    )
    async def retry_failed_asr_task(
        id: uuid.UUID,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> Accepted:
        view = await retry_failed_asr(runtime, id, idempotency_key)
        return Accepted(
            task_id=view.task.id,
            state=TaskState(view.task.state),
            status_url=f"/api/v1/tasks/{view.task.id}",
            resource_id=None,
            resource_url=None,
        )

    @router.post(
        "/live-sessions/{session_id}/reprocess",
        operation_id="reprocessLiveStage",
        dependencies=write_auth,
        tags=["live"],
    )
    async def reprocess_live_stage(
        session_id: uuid.UUID,
        body: LiveReprocessRequest,
        idempotency_key: Annotated[
            str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
        ],
    ) -> LiveReprocessResult:
        if body.confirm and body.confirm != idempotency_key:
            raise IdempotencyConflict("确认标识与预览摘要不匹配。")
        return await reprocess(runtime, session_id, body)

    @router.delete(
        "/live-sessions/{session_id}",
        operation_id="deleteLiveRecord",
        dependencies=write_auth,
        status_code=204,
        tags=["live"],
    )
    async def remove_live(
        session_id: uuid.UUID,
        if_match: Annotated[str, Header(alias="If-Match")],
        abandon_failed_asr: bool = False,
    ) -> None:
        await delete_record(
            runtime.database,
            "live",
            session_id,
            if_match,
            abandon_failed_asr=abandon_failed_asr,
        )

    @router.get(
        "/tasks",
        response_model=TaskPage,
        operation_id="listTasks",
        dependencies=auth,
    )
    async def list_tasks(
        request: Request,
        state: TaskState | None = None,
        states: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        kind: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        kinds: Annotated[str | None, Query(min_length=1, max_length=800)] = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        live_session_id: uuid.UUID | None = None,
        unrecovered: bool = False,
        sequence: Annotated[int | None, Query(ge=0, le=2_147_483_647)] = None,
        created_from: TaskTimestamp | None = None,
        created_before: TaskTimestamp | None = None,
        platform: TaskPlatform | None = None,
        account_id: uuid.UUID | None = None,
        model_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        prompt_version_id: uuid.UUID | None = None,
        prompt_usage: PromptUsage | None = None,
        glossary_version_id: uuid.UUID | None = None,
        billing_state: BillingState | None = None,
        sort: TaskSort | None = None,
        focus: TaskFocus | None = None,
        include_summary: bool = False,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> TaskPage:
        if len(request.query_params.multi_items()) != len(request.query_params):
            raise InvalidTaskInput("任务查询参数不能重复。")
        filters = TaskFilters(
            state=state,
            states=_parse_task_states(states),
            kind=kind,
            kinds=_parse_task_kinds(kinds),
            q=q,
            live_session_id=live_session_id,
            unrecovered=unrecovered,
            sequence=sequence,
            created_from=created_from,
            created_before=created_before,
            platform=platform,
            account_id=account_id,
            model_id=model_id,
            prompt_version_id=prompt_version_id,
            prompt_usage=prompt_usage,
            glossary_version_id=glossary_version_id,
            billing_state=billing_state,
            sort=sort,
            focus=focus,
            include_summary=include_summary,
        )
        rows, next_cursor, total, summary = await runtime.query_tasks(
            filters, limit=limit, cursor=cursor
        )
        return TaskPage(
            prompt_usage=prompt_usage,
            prompt_version_id=prompt_version_id if prompt_usage else None,
            items=[row.dto() for row in rows],
            next_cursor=next_cursor,
            total_count=total,
            sort=sort,
            summary=summary,
        )

    @router.get(
        "/tasks/{id}",
        response_model=TaskDetail,
        operation_id="getTasksItem",
        dependencies=auth,
    )
    async def get_task(id: uuid.UUID) -> TaskDetail:
        view = await runtime.get_task(id, visible_only=True)
        return TaskDetail(
            **view.dto().model_dump(),
            delete_blocker=view.delete_blocker,
            outcome=await _task_outcome(runtime, view),
        )

    @router.get("/tasks/{id}/trace", operation_id="getTaskTrace", dependencies=auth)
    async def get_task_trace(
        id: uuid.UUID,
        section: TraceSection,
        limit: Annotated[int, Query(ge=1, le=100)] = 10,
        cursor: Annotated[str | None, Query(max_length=128)] = None,
    ) -> TaskTracePage:
        return await read_task_trace(runtime.database, id, section, limit, cursor)

    @router.get(
        "/tasks/{id}/attempts",
        response_model=AttemptPage,
        operation_id="listAttempts",
        dependencies=auth,
    )
    async def list_attempts(
        id: uuid.UUID,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
    ) -> AttemptPage:
        rows, next_cursor, total = await runtime.list_attempts(
            id,
            limit=limit,
            cursor=cursor,
        )
        return AttemptPage(
            items=[_attempt_dto(row) for row in rows],
            next_cursor=next_cursor,
            total_count=total,
        )

    @router.post(
        "/tasks/{id}/cancel",
        response_model=Ack,
        operation_id="cancelTask",
        dependencies=write_auth,
    )
    async def cancel_task(
        id: uuid.UUID,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> Ack:
        del x_csrf_token, idempotency_key
        await runtime.request_cancel(id, reason="cancel_requested")
        return Ack()

    @router.post(
        "/tasks/{id}/pause",
        response_model=Ack,
        operation_id="pauseTask",
        dependencies=write_auth,
    )
    async def pause_task(
        id: uuid.UUID,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> Ack:
        del x_csrf_token, idempotency_key
        await runtime.request_pause(id, reason="pause_requested")
        return Ack()

    @router.post(
        "/tasks/{id}/resume",
        response_model=TaskDTO,
        operation_id="resumeTask",
        dependencies=write_auth,
    )
    async def resume_task(
        id: uuid.UUID,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> TaskDTO:
        del x_csrf_token, idempotency_key
        return (await runtime.resume(id)).dto()

    @router.post(
        "/tasks/{id}/rerun",
        response_model=Accepted,
        status_code=202,
        operation_id="rerunTask",
        dependencies=write_auth,
    )
    async def rerun_task(
        id: uuid.UUID,
        body: RerunRequest,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> JSONResponse:
        del x_csrf_token
        rerun = await runtime.rerun(
            id,
            stage=body.stage,
            use_latest_config=body.use_latest_config,
            reason=body.reason,
            request_key=idempotency_key,
        )
        task_dto = rerun.dto()
        status_url = f"/api/v1/tasks/{task_dto.id}"
        response = {
            "task_id": str(task_dto.id),
            "state": task_dto.state.value,
            "status_url": status_url,
            "resource_id": None,
            "resource_url": None,
        }
        return JSONResponse(
            status_code=202,
            content=response,
            headers={"Location": status_url},
        )

    return router


def build_event_router(
    database: Database,
    *,
    require_session: Dependency,
    storage: StorageSnapshot | None = None,
    heartbeat_seconds: float = 15.0,
    poll_seconds: float = 1.0,
    batch_size: int = 200,
    validate_connection: ConnectionValidator | None = None,
    session_check_seconds: float = 2.0,
) -> APIRouter:
    router = APIRouter(tags=["events"])
    stream_store = EventStreamStore(database)
    snapshots = SnapshotService(database, storage=storage)
    auth = [Depends(require_session)]

    @router.get(
        "/snapshot",
        response_model=SnapshotDTO,
        operation_id="getSnapshot",
        dependencies=auth,
    )
    async def get_snapshot() -> SnapshotDTO:
        return await snapshots.build()

    @router.get(
        "/stream",
        operation_id="streamEvents",
        dependencies=auth,
        responses={
            200: {
                "description": "UTF-8 SSE frames; see schemas/events/event.schema.json",
                "content": {"text/event-stream": {"schema": {"type": "string"}}},
            }
        },
    )
    async def stream_events(
        request: Request,
        epoch: Annotated[uuid.UUID, Query()],
        after: Annotated[str, Query(pattern=r"^[0-9]+$")],
        last_event_id: Annotated[
            str | None,
            Header(alias="Last-Event-ID", pattern=r"^[0-9]+$"),
        ] = None,
    ) -> StreamingResponse:
        cursor = int(last_event_id if last_event_id is not None else after)

        async def generator() -> AsyncIterator[str]:
            nonlocal cursor
            yield "retry: 3000\n\n"
            last_write = asyncio.get_running_loop().time()
            next_session_check = 0.0
            while True:
                if await request.is_disconnected():
                    return
                now = asyncio.get_running_loop().time()
                if validate_connection is not None and now >= next_session_check:
                    if not await validate_connection(request):
                        return
                    next_session_check = now + session_check_seconds
                batch = await stream_store.read_batch(
                    expected_epoch=epoch,
                    after=cursor,
                    limit=batch_size,
                )
                if batch.reset_reason is not None:
                    yield format_reset(batch.reset_reason)
                    return
                if batch.state.events:
                    for event in batch.state.events:
                        yield format_sse_event(event)
                        cursor = int(event.event_id)
                    last_write = asyncio.get_running_loop().time()
                    continue
                elapsed = asyncio.get_running_loop().time() - last_write
                if elapsed >= heartbeat_seconds:
                    yield format_heartbeat()
                    last_write = asyncio.get_running_loop().time()
                else:
                    await asyncio.sleep(min(poll_seconds, heartbeat_seconds - elapsed))

        return StreamingResponse(
            generator(),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    return router


def install_runtime_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RuntimeErrorBase)
    async def runtime_error_handler(
        request: Request,
        error: RuntimeErrorBase,
    ) -> JSONResponse:
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        problem = Problem(
            type="about:blank",
            title=error.code.replace("_", " ").title(),
            status=error.http_status,
            detail=str(error),
            code=error.code,
            request_id=request_id,
            retryable=error.retryable,
        )
        return JSONResponse(
            status_code=error.http_status,
            content=problem.model_dump(mode="json", exclude_none=True),
            media_type="application/problem+json",
            headers={"X-Request-ID": request_id},
        )


def mount_runtime_routes(
    app: Any,
    database: Database,
    config: RuntimeConfig,
    *,
    require_session: Dependency,
    require_csrf: Dependency,
    storage: StorageSnapshot | None = None,
    heartbeat_seconds: float = 15.0,
    poll_seconds: float = 1.0,
    validate_connection: ConnectionValidator | None = None,
    session_check_seconds: float = 2.0,
) -> TaskRuntime:
    """M0-03 composition hook; no global app/auth file is modified here."""
    runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
    app.include_router(
        build_task_router(
            runtime,
            require_session=require_session,
            require_csrf=require_csrf,
        ),
        prefix="/api/v1",
    )
    app.include_router(
        build_event_router(
            database,
            require_session=require_session,
            storage=storage,
            heartbeat_seconds=heartbeat_seconds,
            poll_seconds=poll_seconds,
            validate_connection=validate_connection,
            session_check_seconds=session_check_seconds,
        ),
        prefix="/api/v1",
    )
    install_runtime_exception_handlers(app)
    app.state.task_runtime = runtime
    return runtime


def _attempt_dto(attempt: TaskAttempt) -> AttemptDTO:
    error = attempt.error if isinstance(attempt.error, dict) else {}
    error_code = issue_code(error.get("code"), error.get("reason"))
    duration_ms = None
    if attempt.started_at and attempt.ended_at and attempt.ended_at >= attempt.started_at:
        duration_ms = (attempt.ended_at - attempt.started_at) // timedelta(milliseconds=1)
    return AttemptDTO(
        duration_ms=duration_ms,
        id=attempt.id,
        attempt_no=attempt.attempt_no,
        state=attempt.state,
        started_at=attempt.started_at,
        ended_at=attempt.ended_at,
        error_code=error_code,
    )


__all__ = [
    "ConnectionValidator",
    "build_event_router",
    "build_task_router",
    "install_runtime_exception_handlers",
    "mount_runtime_routes",
]
