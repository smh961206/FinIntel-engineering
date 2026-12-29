"""系统设置与只读证据。仅允许变更白名单运行规则，不返回凭据或完整审计载荷。"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, get_args

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.api_receipt import WriteKey, write_receipt
from finintel.auth.models import SessionRecord
from finintel.config.models import EffectiveSettings
from finintel.db.models import (
    AuditLog,
    AuthSession,
    BackupRun,
    LocalSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
)
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.notice_storage import MediaSpaceProbe, space_pressure
from finintel.runtime.api import Dependency
from finintel.runtime_settings import (
    RuntimeSettings,
    RuntimeSettingWrite,
    StaleRevision,
    UnreadableSettings,
    read_rules,
    update_rule,
)

Operation = Literal[
    "system.runtime_published",
    "external_services.policy_published",
    "external_services.runtime_published",
    "external_services.deepseek_credential_published",
    "external_services.financial_credential_published",
    "external_services.policy_rolled_back",
    "glossary.published",
    "glossary.rolled_back",
]
RunState = Literal["pending", "running", "succeeded", "failed", "cancelled", "unknown"]
ScanState = Literal["pending", "scanned", "confirmed", "cancelled", "expired", "failed", "unknown"]


class RecordingSpace(BaseModel):
    total: int = Field(gt=0)
    used: int = Field(ge=0)
    free: int = Field(ge=0)
    pressure: Literal["normal", "warning", "critical"]


class RegisteredMedia(BaseModel):
    total: int = Field(ge=0)
    video: int = Field(ge=0)
    audio: int = Field(ge=0)
    image: int = Field(ge=0)
    other: int = Field(ge=0)
    held: int = Field(ge=0)


class MaintenanceRecord(BaseModel):
    state: RunState
    created_at: AwareDatetime
    finished_at: AwareDatetime | None
    automatic: bool = False
    off_device_verified: bool = False
    local_database_verified_at: AwareDatetime | None = None


class ConfigurationChange(BaseModel):
    operation: Operation
    created_at: AwareDatetime


class SystemLimits(BaseModel):
    recordings: int = Field(gt=0)
    asr_per_session: int = Field(gt=0)
    timeline_per_session: int = Field(gt=0)
    retry_max_attempts: int = Field(ge=0)
    heartbeat_seconds: int = Field(gt=0)
    lease_timeout_seconds: int = Field(gt=0)
    retention_days: int = Field(gt=0)
    asr_temp_hours: int = Field(gt=0)
    keep_images: bool
    keep_text: bool
    protect_pending: bool
    daily_keep: int = Field(gt=0)
    weekly_keep: int = Field(gt=0)
    include_av: bool
    rpo_hours_target: int = Field(gt=0)
    rto_hours_target: int = Field(gt=0)


class SystemOverview(BaseModel):
    limits: SystemLimits
    checked_at: AwareDatetime
    space: RecordingSpace | None
    media: RegisteredMedia | None
    backup: MaintenanceRecord | None
    restore: MaintenanceRecord | None
    last_backup_at: AwareDatetime | None
    changes: list[ConfigurationChange] = Field(max_length=8)


class SystemAccess(BaseModel):
    checked_at: AwareDatetime
    created_at: AwareDatetime
    idle_expires_at: AwareDatetime
    absolute_expires_at: AwareDatetime
    password_authenticated: bool
    password_required: bool
    lan_enabled: bool
    remote_enabled: bool
    cookie_secure: bool
    other_sessions: int = Field(ge=0)
    recent_activity: list[AwareDatetime] = Field(max_length=10)


class PlatformScanRecord(BaseModel):
    state: ScanState
    created_at: AwareDatetime


class PlatformHistory(BaseModel):
    items: list[PlatformScanRecord] = Field(max_length=10)


async def registered_media(db: AsyncSession) -> RegisteredMedia:
    # 一份文件可能有多份引用和多条 hold。只在 blob 上累加，不从差额推算可删除量。
    held = (
        select(MediaHold.id)
        .where(MediaHold.artifact_id == MediaArtifact.id, MediaHold.released_at.is_(None))
        .exists()
    )
    protected = (
        select(MediaArtifact.id)
        .where(
            MediaArtifact.blob_id == MediaBlob.id,
            MediaArtifact.released_at.is_(None),
            or_(MediaArtifact.pinned, MediaArtifact.retention_class == "permanent", held),
        )
        .exists()
    )
    size = func.sum(MediaBlob.size_bytes)
    row = (
        await db.execute(
            select(
                size,
                size.filter(MediaBlob.mime_type.startswith("video/")),
                size.filter(MediaBlob.mime_type.startswith("audio/")),
                size.filter(MediaBlob.mime_type.startswith("image/")),
                size.filter(protected),
            ).where(MediaBlob.state == "ready")
        )
    ).one()
    total, video, audio, image, held_bytes = (int(value or 0) for value in row)
    return RegisteredMedia(
        total=total,
        video=video,
        audio=audio,
        image=image,
        other=total - video - audio - image,
        held=held_bytes,
    )


async def latest_run(
    db: AsyncSession, kind: Literal["backup", "restore"]
) -> MaintenanceRecord | None:
    row = (
        await db.execute(
            select(
                BackupRun.state,
                BackupRun.created_at,
                BackupRun.finished_at,
                BackupRun.manifest["restore_checked_at"].astext.label("verification_time"),
                BackupRun.manifest.contains(
                    {
                        "type": "manual_local_database",
                        "verification": "isolated_pg17_logical",
                        "off_device": False,
                        "include_av": False,
                    }
                ).label("manual"),
                BackupRun.manifest.contains({"type": "scheduled_database"}).label("automatic"),
                BackupRun.manifest.contains(
                    {
                        "verification": "isolated_pg17_logical",
                        "include_av": False,
                        "off_device": False,
                    }
                ).label("local"),
                BackupRun.manifest.contains(
                    {
                        "verification": "isolated_pg17_logical",
                        "include_av": False,
                        "off_device": True,
                        "replica": "read_back_verified",
                    }
                ).label("replica"),
            )
            .where(BackupRun.kind == kind)
            .order_by(BackupRun.created_at.desc(), BackupRun.id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    state = row.state.lower()
    checked = None
    if (
        kind == "backup"
        and state == "succeeded"
        and (row.manual or (row.automatic and (row.local or row.replica)))
        and row.finished_at
    ):
        try:
            stamp = datetime.fromisoformat(row.verification_time or "")
            if stamp.tzinfo and row.finished_at <= stamp <= datetime.now(UTC):
                checked = stamp
        except ValueError:
            pass
    return MaintenanceRecord(
        automatic=kind == "backup" and bool(row.automatic),
        off_device_verified=bool(checked and row.automatic and row.replica),
        local_database_verified_at=checked,
        state=state if state in get_args(RunState) else "unknown",
        created_at=row.created_at,
        finished_at=row.finished_at,
    )


def system_limits(settings: EffectiveSettings) -> SystemLimits:
    return SystemLimits(
        recordings=settings.queues.limits.recordings,
        asr_per_session=settings.queues.limits.asr_per_session,
        timeline_per_session=settings.queues.limits.timeline_per_session,
        retry_max_attempts=settings.queues.limits.retry_max_attempts,
        heartbeat_seconds=settings.queues.limits.heartbeat_seconds,
        lease_timeout_seconds=settings.queues.limits.lease_timeout_seconds,
        retention_days=settings.defaults.media.retention_days,
        asr_temp_hours=settings.defaults.media.asr_temp_hours,
        keep_images=settings.defaults.media.keep_images,
        keep_text=settings.defaults.media.keep_text,
        protect_pending=settings.defaults.media.protect_pending,
        daily_keep=settings.defaults.backup.daily_keep,
        weekly_keep=settings.defaults.backup.weekly_keep,
        include_av=settings.defaults.backup.include_av,
        rpo_hours_target=settings.defaults.backup.rpo_hours_target,
        rto_hours_target=settings.defaults.backup.rto_hours_target,
    )


def build_system_router(
    database: Database,
    settings: EffectiveSettings,
    require_session: Dependency,
    require_csrf: Dependency,
    digest: Callable[[bytes], str],
) -> APIRouter:
    router = APIRouter(prefix="/system", tags=["settings"], dependencies=[Depends(require_session)])
    probe = MediaSpaceProbe(settings.deployment.media_dir)

    @router.get("/overview", operation_id="getSystemOverview")
    async def overview(include_media: bool = False) -> SystemOverview:
        space = await probe.read()
        checked = datetime.now(UTC)
        async with database.session() as db:
            await page_snapshot(db)
            changes = await db.execute(
                select(AuditLog.operation, AuditLog.created_at)
                .where(AuditLog.operation.in_(get_args(Operation)))
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .limit(8)
            )
            return SystemOverview(
                limits=system_limits(settings),
                checked_at=checked,
                space=RecordingSpace(
                    total=space.total,
                    used=space.used,
                    free=space.free,
                    pressure=space_pressure(space),
                )
                if space
                else None,
                media=await registered_media(db) if include_media else None,
                backup=await latest_run(db, "backup"),
                restore=await latest_run(db, "restore"),
                last_backup_at=await db.scalar(
                    select(func.max(BackupRun.finished_at)).where(
                        BackupRun.kind == "backup", func.lower(BackupRun.state) == "succeeded"
                    )
                ),
                changes=[ConfigurationChange.model_validate(row) for row in changes.mappings()],
            )

    @router.get("/runtime-settings", operation_id="getRuntimeSettings")
    async def get_runtime_settings() -> RuntimeSettings:
        async with database.session() as db:
            try:
                return await read_rules(db, settings)
            except UnreadableSettings:
                raise HTTPException(503, "运行设置读取失败") from None

    @router.post(
        "/runtime-settings",
        operation_id="publishRuntimeSetting",
        dependencies=[Depends(require_csrf)],
    )
    async def publish_runtime_setting(body: RuntimeSettingWrite, key: WriteKey) -> RuntimeSettings:
        identity = ("local", "publishRuntimeSetting", digest(f"system.runtime:{key}".encode()))
        async with database.session_factory.begin() as db:
            receipt = await write_receipt(db, identity, digest(body.model_dump_json().encode()))
            if receipt.response_body is not None:
                return RuntimeSettings.model_validate(receipt.response_body)
            try:
                state = await update_rule(db, settings, body)
            except UnreadableSettings:
                raise HTTPException(503, "运行设置读取失败，已保留原值") from None
            except StaleRevision:
                raise HTTPException(409, "运行设置已更新，请重新核对") from None
            except ValueError:
                raise HTTPException(422, "超出可调整范围") from None
            receipt.response_status = 200
            receipt.response_body = state.model_dump(mode="json")
            return state

    @router.get("/access", operation_id="getSystemAccess")
    async def access(request: Request) -> SystemAccess:
        current: SessionRecord = request.state.session_record
        config = settings.access
        checked = datetime.now(UTC)
        async with database.session() as db:
            await page_snapshot(db)
            rows = (
                await db.execute(
                    select(LocalSession.last_seen_at, func.count().over().label("total"))
                    .where(
                        LocalSession.id != current.id,
                        LocalSession.authenticated.is_(True),
                        LocalSession.revoked_at.is_(None),
                        LocalSession.idle_expires_at > func.now(),
                        LocalSession.absolute_expires_at > func.now(),
                    )
                    .order_by(LocalSession.last_seen_at.desc())
                    .limit(10)
                )
            ).all()
            return SystemAccess(
                checked_at=checked,
                created_at=current.created_at,
                idle_expires_at=current.idle_expires_at,
                absolute_expires_at=current.absolute_expires_at,
                password_authenticated=current.password_authenticated,
                password_required=config.password_required,
                lan_enabled=config.lan_enabled,
                remote_enabled=config.remote_enabled,
                cookie_secure=config.cookie_secure,
                other_sessions=rows[0].total if rows else 0,
                recent_activity=[row.last_seen_at for row in rows],
            )

    @router.get("/platform-history", operation_id="getPlatformHistory")
    async def history(platform: Literal["douyin", "bilibili"]) -> PlatformHistory:
        async with database.session() as db:
            await page_snapshot(db)
            rows = await db.execute(
                select(AuthSession.state, AuthSession.created_at, AuthSession.expires_at)
                .where(AuthSession.platform == platform)
                .order_by(AuthSession.created_at.desc(), AuthSession.id.desc())
                .limit(10)
            )
            records = []
            now = datetime.now(UTC)
            for state, created, expires in rows:
                if state in ("pending", "scanned") and expires <= now:
                    state = "expired"
                records.append(
                    PlatformScanRecord(
                        state=state if state in get_args(ScanState) else "unknown",
                        created_at=created,
                    )
                )
            return PlatformHistory(items=records)

    return router
