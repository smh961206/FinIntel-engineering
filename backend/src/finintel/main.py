"""FastAPI entrypoint for local health and same-origin session routes."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from finintel import __version__
from finintel.ai.fake_api import build_fake_ai_task_router
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.service_admin import build_service_admin_router
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
)
from finintel.auth.fake_api import build_fake_platform_auth_router
from finintel.auth.models import (
    AuthenticationError,
    LoginRateLimited,
    SecurityViolation,
)
from finintel.auth.platform_api import build_platform_router
from finintel.auth.service import SessionService
from finintel.collection.creator_api import build_creator_router
from finintel.config.models import Role
from finintel.heartbeat import count_activity, publish_activity, record_duration
from finintel.live_read import build_live_router
from finintel.notice_api import build_notice_router
from finintel.recording.bookmarks import build_bookmark_router
from finintel.recording.playback import build_playback_router
from finintel.runtime.api import install_runtime_exception_handlers, mount_runtime_routes
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.fake_api import build_fake_task_router
from finintel.runtime.snapshot import StorageSnapshot
from finintel.system_api import build_system_router
from finintel.transcription.glossary_api import build_glossary_router

SESSION_COOKIE = "finintel_session"


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Session(ApiModel):
    authenticated: bool
    password_required: bool
    csrf_token: str


class Login(ApiModel):
    password: str = Field(min_length=1, max_length=4096)


class Ack(ApiModel):
    ok: Literal[True] = True


class HealthComponent(ApiModel):
    name: str
    status: str


class Health(ApiModel):
    status: Literal["ok", "degraded", "unavailable"]
    components: list[HealthComponent]
    at: datetime


class Problem(ApiModel):
    type: str
    title: str
    status: int
    detail: str | None = None
    code: str
    request_id: str
    retryable: bool
    field_errors: list[dict[str, str]] | None = None


def _problem(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    payload = Problem(
        type="about:blank",
        title=title,
        status=status,
        detail=detail,
        code=code,
        request_id=request_id,
        retryable=retryable,
    )
    return JSONResponse(
        payload.model_dump(mode="json", exclude_none=True),
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


def _runtime(request: Request) -> RuntimeContext:
    runtime: RuntimeContext | None = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise RuntimeError("application runtime is not initialized")
    return runtime


def _set_session_cookie(
    response: Response,
    *,
    runtime: RuntimeContext,
    value: str,
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        value,
        max_age=runtime.settings.access.session_max_seconds,
        httponly=True,
        secure=runtime.settings.access.cookie_secure,
        samesite="strict",
        path="/",
    )


def _session_payload(runtime: RuntimeContext, grant: Any) -> Session:
    return Session(
        authenticated=bool(grant.record.authenticated),
        password_required=runtime.settings.access.password_required,
        csrf_token=str(grant.csrf_token),
    )


def _session_service(request: Request) -> SessionService:
    return _runtime(request).require_session_service()


async def _require_session_dependency(request: Request) -> None:
    record = await _session_service(request).require_active(request.cookies.get(SESSION_COOKIE))
    if not record.authenticated:
        raise AuthenticationError("authenticated session required")
    request.state.session_record = record


async def _require_csrf_dependency(
    request: Request,
    csrf_token: str = Header(alias="X-CSRF-Token", min_length=1),
) -> None:
    record = getattr(request.state, "session_record", None)
    if record is None:
        record = await _session_service(request).require_active(request.cookies.get(SESSION_COOKIE))
        if not record.authenticated:
            raise AuthenticationError("authenticated session required")
    _session_service(request).validate_csrf(record, csrf_token)


async def validate_sse_session(request: Request) -> bool:
    """Revalidate session state without extending the idle deadline."""
    try:
        record = await _session_service(request).require_active(request.cookies.get(SESSION_COOKIE))
    except AuthenticationError:
        return False
    return record.authenticated


def _host_allowed(runtime: RuntimeContext, header: str | None) -> bool:
    if not header:
        return False
    try:
        hostname = urlsplit(f"//{header}").hostname
    except ValueError:
        return False
    return hostname in runtime.settings.access.allowed_hosts


def _origin_allowed(runtime: RuntimeContext, header: str | None) -> bool:
    return header is not None and header in runtime.settings.access.allowed_origins


def create_app(
    *, runtime: RuntimeContext | None = None, auth_socket: Path | None = None
) -> FastAPI:
    """Create the API app; a supplied runtime is intended for isolated tests."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        owns_runtime = runtime is None
        active = runtime or await RuntimeContext.build(Role.API)
        application.state.runtime = active
        if owns_runtime:
            await require_recovery_marker(
                active.database,
                schema_revision=CURRENT_MIGRATION_REVISION,
                business_tables=EXPECTED_BUSINESS_TABLES,
            )
        if hasattr(active, "database") and not getattr(
            application.state,
            "business_runtime_mounted",
            False,
        ):
            task_runtime = mount_runtime_routes(
                application,
                active.database,
                runtime_config_from_environment(),
                require_session=_require_session_dependency,
                require_csrf=_require_csrf_dependency,
                storage=StorageSnapshot(state="not_available_in_m0_04"),
                validate_connection=validate_sse_session,
                session_check_seconds=0.5,
            )
            application.include_router(
                build_notice_router(
                    active.database,
                    active.require_session_service().auth_request_digest,
                    require_session=_require_session_dependency,
                    require_csrf=_require_csrf_dependency,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_system_router(
                    active.database,
                    active.settings,
                    _require_session_dependency,
                    _require_csrf_dependency,
                    active.require_session_service().auth_request_digest,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_live_router(active.database, _require_session_dependency),
                prefix="/api/v1",
            )
            application.include_router(
                build_bookmark_router(
                    active.database, _require_session_dependency, _require_csrf_dependency
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_playback_router(
                    active.database,
                    _require_session_dependency,
                    active.settings.deployment.media_dir,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_creator_router(
                    active.database,
                    active.require_session_service().auth_request_digest,
                    socket=auth_socket,
                    require_session=_require_session_dependency,
                    require_csrf=_require_csrf_dependency,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_prompt_admin_router(
                    active.database,
                    active.settings.deployment.config_dir.parent,
                    active.require_session_service().auth_request_digest,
                    task_runtime=task_runtime,
                    require_session=_require_session_dependency,
                    require_csrf=_require_csrf_dependency,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_glossary_router(
                    active.database,
                    active.settings.deployment.config_dir / "ai/correction-glossary.yaml",
                    active.require_session_service().auth_request_digest,
                    require_session=_require_session_dependency,
                    require_csrf=_require_csrf_dependency,
                ),
                prefix="/api/v1",
            )
            application.include_router(
                build_service_admin_router(
                    active.database,
                    active.require_session_service().auth_request_digest,
                    require_session=_require_session_dependency,
                    require_csrf=_require_csrf_dependency,
                    model_config_path=active.settings.deployment.config_dir / "ai/models.yaml",
                    provider_cipher=active.provider_cipher,
                ),
                prefix="/api/v1",
            )
            if auth_socket is not None:
                application.include_router(
                    build_platform_router(
                        active.database,
                        auth_socket,
                        active.require_session_service().auth_request_digest,
                        validate_connection=validate_sse_session,
                        require_session=_require_session_dependency,
                        require_csrf=_require_csrf_dependency,
                    ),
                    prefix="/api/v1",
                )
            elif active.settings.runtime.mode == "fake":
                application.include_router(
                    build_fake_task_router(
                        task_runtime,
                        require_session=_require_session_dependency,
                        require_csrf=_require_csrf_dependency,
                    ),
                    prefix="/api/v1",
                )
                application.include_router(
                    build_fake_ai_task_router(
                        task_runtime,
                        active.database,
                        require_session=_require_session_dependency,
                        require_csrf=_require_csrf_dependency,
                    ),
                    prefix="/api/v1",
                )
                application.include_router(
                    build_fake_platform_auth_router(
                        require_session=_require_session_dependency,
                        require_csrf=_require_csrf_dependency,
                    ),
                    prefix="/api/v1",
                )
            application.state.task_runtime = task_runtime
            application.state.business_runtime_mounted = True
        try:
            yield
        finally:
            if owns_runtime:
                await active.close()

    application = FastAPI(
        title="FinIntel API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    def custom_openapi() -> dict[str, Any]:
        if application.openapi_schema is not None:
            return application.openapi_schema
        schema = get_openapi(
            title=application.title,
            version=application.version,
            description=application.description,
            routes=application.routes,
        )
        schema["openapi"] = "3.1.1"
        components = schema.setdefault("components", {})
        components.setdefault("securitySchemes", {})["sessionCookie"] = {
            "type": "apiKey",
            "in": "cookie",
            "name": SESSION_COOKIE,
        }
        schema["security"] = [{"sessionCookie": []}]
        application.openapi_schema = schema
        return schema

    application.openapi = custom_openapi  # type: ignore[method-assign]
    install_runtime_exception_handlers(application)

    @application.middleware("http")
    async def security_boundary(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        try:
            active = _runtime(request)
        except RuntimeError:
            return _problem(
                request,
                status=503,
                code="NOT_READY",
                title="Service not ready",
                detail="Application runtime is unavailable.",
                retryable=True,
            )
        if not _host_allowed(active, request.headers.get("host")):
            return _problem(
                request,
                status=421,
                code="INVALID_HOST",
                title="Invalid Host",
                detail="Host is not in the local allowlist.",
            )
        forged_headers = (
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
            "x-forwarded-proto",
            "x-real-ip",
        )
        if any(header in request.headers for header in forged_headers):
            return _problem(
                request,
                status=400,
                code="PROXY_HEADERS_FORBIDDEN",
                title="Proxy headers forbidden",
                detail="Forwarding headers are not trusted.",
            )
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not _origin_allowed(
            active, request.headers.get("origin")
        ):
            return _problem(
                request,
                status=403,
                code="ORIGIN_REJECTED",
                title="Origin rejected",
                detail="Request Origin must exactly match an allowed local origin.",
            )
        started = time.monotonic_ns()
        failed = True
        try:
            response = await call_next(request)
            failed = response.status_code >= 400
        finally:
            # 登录校验或连接超时也计入。仅用注册操作名，不记录路径、参数或业务 ID。
            operation = getattr(request.scope.get("route"), "operation_id", None)
            if operation:
                metric = f"api.{operation.lower()}"
                record_duration(metric, (time.monotonic_ns() - started) // 1000)
                if failed:
                    count_activity(f"{metric}.errors")
                if operation == "getHealth":
                    publish_activity("api")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith(
            (
                "/api/v1/session",
                "/api/v1/health",
                "/api/v1/credentials",
                "/api/v1/auth-sessions",
                "/api/v1/notifications",
                "/api/v1/system/",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    @application.exception_handler(AuthenticationError)
    async def authentication_error(request: Request, error: AuthenticationError) -> JSONResponse:
        del error
        return _problem(
            request,
            status=401,
            code="AUTHENTICATION_REQUIRED",
            title="Authentication required",
            detail="Session or credentials are invalid.",
            headers={"WWW-Authenticate": "Cookie"},
        )

    @application.exception_handler(SecurityViolation)
    async def security_violation(request: Request, error: SecurityViolation) -> JSONResponse:
        del error
        return _problem(
            request,
            status=403,
            code="CSRF_REJECTED",
            title="CSRF rejected",
            detail="A valid session-bound CSRF token is required.",
        )

    @application.exception_handler(LoginRateLimited)
    async def login_rate_limited(request: Request, error: LoginRateLimited) -> JSONResponse:
        return _problem(
            request,
            status=429,
            code="LOGIN_RATE_LIMITED",
            title="Too many login attempts",
            detail="Login is temporarily blocked.",
            retryable=True,
            headers={"Retry-After": str(error.retry_after_seconds)},
        )

    @application.exception_handler(RequestValidationError)
    async def request_validation_error(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", uuid.uuid4().hex)
        field_errors = [
            {
                "field": ".".join(str(part) for part in item["loc"] if part != "body"),
                "message": str(item["msg"]),
            }
            for item in error.errors()
        ]
        payload = Problem(
            type="about:blank",
            title="Request validation failed",
            status=422,
            code="VALIDATION_ERROR",
            request_id=request_id,
            retryable=False,
            field_errors=field_errors,
        )
        return JSONResponse(
            payload.model_dump(mode="json", exclude_none=True),
            status_code=422,
            media_type="application/problem+json",
        )

    @application.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        return _problem(
            request,
            status=error.status_code,
            code=f"HTTP_{error.status_code}",
            title=str(error.detail),
            detail=str(error.detail),
        )

    @application.exception_handler(RuntimeError)
    async def runtime_error(request: Request, error: RuntimeError) -> JSONResponse:
        del error
        return _problem(
            request,
            status=500,
            code="INTERNAL_ERROR",
            title="Internal error",
            detail="The request could not be completed.",
            retryable=True,
        )

    router = APIRouter(prefix="/api/v1")

    @router.get(
        "/health",
        response_model=Health,
        operation_id="getHealth",
        openapi_extra={"security": []},
    )
    async def health(request: Request) -> Health:
        active = _runtime(request)
        mode = "auth" if auth_socket is not None else active.settings.runtime.mode
        components: list[HealthComponent] = [
            HealthComponent(name="liveness", status="ok"),
            HealthComponent(name="config", status="ok"),
            HealthComponent(
                name="runtime",
                status=(f"mode:{mode},capture:off,paid:off,remote:off"),
            ),
        ]
        status: Literal["ok", "degraded", "unavailable"] = "ok"
        try:
            await active.database.ping()
            components.append(HealthComponent(name="database", status="ok"))
            revision = await active.schema_revision()
            if revision == CURRENT_MIGRATION_REVISION:
                components.append(
                    HealthComponent(name="schema", status=f"ok:{CURRENT_MIGRATION_REVISION}")
                )
            else:
                components.append(
                    HealthComponent(name="schema", status=f"mismatch:{revision or 'missing'}")
                )
                status = "unavailable"
            tables = await active.business_table_count()
            if tables != EXPECTED_BUSINESS_TABLES:
                components.append(HealthComponent(name="table_count", status=f"mismatch:{tables}"))
                status = "unavailable"
            else:
                components.append(HealthComponent(name="table_count", status="ok"))
            if revision == CURRENT_MIGRATION_REVISION and tables == EXPECTED_BUSINESS_TABLES:
                try:
                    marker = await require_recovery_marker(
                        active.database,
                        schema_revision=CURRENT_MIGRATION_REVISION,
                        business_tables=EXPECTED_BUSINESS_TABLES,
                    )
                except Exception:
                    components.append(HealthComponent(name="recovery", status="unavailable"))
                    status = "unavailable"
                else:
                    components.append(
                        HealthComponent(name="recovery", status=f"ok:{marker.event_epoch}")
                    )
            else:
                components.append(HealthComponent(name="recovery", status="unavailable"))
        except Exception:
            components.append(HealthComponent(name="database", status="unavailable"))
            status = "unavailable"
        business_runtime = getattr(request.app.state, "task_runtime", None)
        components.append(
            HealthComponent(
                name="business_runtime",
                status=f"ready:{mode}" if business_runtime is not None else "unavailable",
            )
        )
        if business_runtime is None:
            status = "unavailable"
        return Health(
            status=status,
            components=components,
            at=datetime.now(UTC),
        )

    @router.get(
        "/session",
        response_model=Session,
        operation_id="getSession",
        openapi_extra={"security": []},
    )
    async def get_session(request: Request, response: Response) -> Session:
        active = _runtime(request)
        grant = await active.require_session_service().get_or_create(
            request.cookies.get(SESSION_COOKIE)
        )
        _set_session_cookie(response, runtime=active, value=grant.cookie_value)
        return _session_payload(active, grant)

    @router.post(
        "/session/login",
        response_model=Session,
        operation_id="login",
        openapi_extra={"security": []},
    )
    async def login(
        request: Request,
        response: Response,
        payload: Login,
        csrf_token: str = Header(alias="X-CSRF-Token", min_length=1),
    ) -> Session:
        active = _runtime(request)
        grant = await active.require_session_service().login(
            request.cookies.get(SESSION_COOKIE),
            csrf_token,
            payload.password,
        )
        _set_session_cookie(response, runtime=active, value=grant.cookie_value)
        return _session_payload(active, grant)

    @router.post("/session/logout", response_model=Ack, operation_id="logout")
    async def logout(
        request: Request,
        response: Response,
        csrf_token: str = Header(alias="X-CSRF-Token", min_length=1),
        idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
    ) -> Ack:
        del idempotency_key
        active = _runtime(request)
        await active.require_session_service().logout(
            request.cookies.get(SESSION_COOKIE),
            csrf_token,
        )
        response.delete_cookie(SESSION_COOKIE, path="/")
        return Ack()

    application.include_router(router)
    return application


app = create_app()
