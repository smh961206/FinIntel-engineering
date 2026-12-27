"""仅会话内可读的巡检摘要和通知。标记已读不处理来源业务。"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    ApiIdempotency,
    Creator,
    LiveSession,
    PlatformAccount,
    Setting,
    Task,
)
from finintel.db.models import Notification as Row
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.history import visible
from finintel.notice_editorial import DETAIL_LIMIT, PREFIX, EditorialIssue, editorial_detail
from finintel.notice_read import (
    Filter,
    NotificationReadBatch,
    NotificationReadBatchRequest,
    apply_batch,
    batch_receipt,
    matching_notices,
    prepare_batch,
)
from finintel.notices import HEARTBEAT_KEY, Target, notify_change
from finintel.runtime.api import Dependency
from finintel.runtime.ledger_usage import bill_targets
from finintel.runtime.models import Ack

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
Match = Annotated[str, Header(alias="If-Match", min_length=1, max_length=128)]
STALE_AFTER = timedelta(seconds=90)


class Notification(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    severity: Literal["critical", "warning", "info"]
    title: str
    body: str
    target: Target
    reason: str
    object_id: UUID | None
    reservation_id: UUID | None = None
    platform: Literal["bilibili", "douyin"] | None
    created_at: AwareDatetime
    last_seen_at: AwareDatetime
    occurrences: int = Field(ge=1)
    revision: int = Field(ge=1)
    read_at: AwareDatetime | None
    resolved_at: AwareDatetime | None
    resolution: str | None
    quality_issues: list[EditorialIssue] | None = Field(
        default=None, max_length=DETAIL_LIMIT, exclude_if=lambda value: value is None
    )

    @field_validator("severity", mode="before")
    @classmethod
    def legacy_severity(cls, value: str) -> str:
        # 旧表未限定严重度。保留原始值，未知级别按普通消息展示。
        return value if value in ("critical", "warning", "info") else "info"


class NotificationPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Notification]
    next_cursor: str | None
    total: int = Field(ge=0)


class NotificationHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "attention", "unknown"]
    checked_at: AwareDatetime | None
    active: int = Field(ge=0)
    unread: int = Field(ge=0)
    critical: int = Field(ge=0)


async def _views(db: AsyncSession, rows: Sequence[Row]) -> list[Notification]:
    """按页核实站内目标。已隐藏的直播或任务不再提供跳转，账务独立可查。"""
    lookups = {
        "live": select(LiveSession.id).where(visible("live", LiveSession.id)),
        "task": select(Task.id).where(visible("task", Task.id)),
        "monitors": select(PlatformAccount.id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.active,
            Creator.archived_at.is_(None),
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.live_enabled,
        ),
    }
    available: set[tuple[str, UUID]] = set()
    for target, query in lookups.items():
        ids = {r.object_id for r in rows if r.target == target and r.object_id is not None}
        if ids:
            found = await db.scalars(query.where(query.selected_columns.id.in_(ids)))
            available.update((target, identifier) for identifier in found)
    reservations: dict[UUID, UUID] = {}
    legacy: set[UUID] = set()
    for row in rows:
        if row.target != "billing":
            continue
        key = row.incident_key or ""
        if key.startswith("pipeline.billing."):
            try:
                reservations[row.id] = UUID(key.removeprefix("pipeline.billing."))
            except ValueError:
                continue  # 预留键损坏时禁止回落到整个任务。
        elif row.object_id:
            legacy.add(row.object_id)
    targets = await bill_targets(db, set(reservations.values()), legacy)
    legacy &= {task for task in targets.values() if task}
    result = []
    for row in rows:
        item = Notification.model_validate(row)
        if item.target == "billing":
            reservation = reservations.get(row.id)
            if reservation in targets and targets[reservation] == item.object_id:
                item.reservation_id = reservation
            elif (row.incident_key or "").startswith(
                "pipeline.billing."
            ) or item.object_id not in legacy:
                item.object_id = None
        elif item.object_id and (item.target, item.object_id) not in available:
            item.object_id = None
        result.append(item)
    return result


async def _page(
    db: AsyncSession, selected: Filter, limit: int, cursor: str | None
) -> NotificationPage:
    await page_snapshot(db)
    query = matching_notices(selected)
    total = await count_matches(db, query)
    if cursor is not None:
        try:
            stamp, identifier = cursor.split("|")
            changed_at = datetime.fromisoformat(stamp)
            if changed_at.utcoffset() is None:
                raise ValueError
            position = (changed_at, UUID(identifier))
        except (ValueError, OverflowError):
            raise HTTPException(400, "通知分页位置无效") from None
        query = query.where(tuple_(Row.changed_at, Row.id) < position)
    rows = (
        await db.scalars(query.order_by(Row.changed_at.desc(), Row.id.desc()).limit(limit + 1))
    ).all()
    after = None
    if len(rows) > limit:
        last = rows[limit - 1]
        after = f"{last.changed_at.isoformat()}|{last.id}"
    return NotificationPage(items=await _views(db, rows[:limit]), next_cursor=after, total=total)


async def _health(db: AsyncSession) -> NotificationHealth:
    await page_snapshot(db)
    heart = await db.scalar(select(Setting.value).where(Setting.key == HEARTBEAT_KEY))
    unresolved = Row.incident_key.is_not(None) & Row.resolved_at.is_(None)
    active, critical, unread = (
        await db.execute(
            select(
                func.count().filter(unresolved),
                func.count().filter(unresolved, Row.severity == "critical"),
                func.count().filter(Row.read_at.is_(None)),
            )
        )
    ).one()
    stamp = (heart or {}).get("checked_at")
    try:
        checked = datetime.fromisoformat(stamp) if isinstance(stamp, str) else None
        if checked and checked.utcoffset() is None:
            checked = None
    except ValueError:
        checked = None
    now = datetime.now(UTC)
    fresh = checked is not None and now - STALE_AFTER <= checked <= now
    return NotificationHealth(
        checked_at=checked,
        status="unknown"
        if not fresh or (heart or {}).get("failed_at")
        else "attention"
        if active
        else "ok",
        active=active,
        critical=critical,
        unread=unread,
    )


def _etag(row: Row) -> str:
    return f'"notification-revision-{row.revision}"'


def build_notice_router(
    database: Database,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(
        prefix="/notifications", tags=["system"], dependencies=[Depends(require_session)]
    )
    writes = [Depends(require_csrf)]

    @router.get("", operation_id="listNotifications")
    async def list_notifications(
        selected: Annotated[Filter, Query(alias="filter")] = "all",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=128)] = None,
    ) -> NotificationPage:
        async with database.session() as db:
            return await _page(db, selected, limit, cursor)

    @router.get("/health", operation_id="getNotificationHealth")
    async def get_health() -> NotificationHealth:
        async with database.session() as db:
            return await _health(db)

    @router.post(
        "/read-batches/prepare", operation_id="prepareNotificationReadBatch", dependencies=writes
    )
    async def prepare(request: NotificationReadBatchRequest, key: Key) -> NotificationReadBatch:
        async with database.session_factory.begin() as db:
            return await prepare_batch(db, digest, key, request)

    @router.post(
        "/read-batches/{id}/apply", operation_id="applyNotificationReadBatch", dependencies=writes
    )
    async def apply(id: UUID, key: Key) -> NotificationReadBatch:
        async with database.session_factory.begin() as db:
            return await apply_batch(db, digest, key, id)

    @router.get("/read-batches/receipt", operation_id="getNotificationReadBatch")
    async def receipt(key: Key, response: Response) -> NotificationReadBatch:
        response.headers["Cache-Control"] = "no-store"
        async with database.session() as db:
            return await batch_receipt(db, digest, key)

    @router.get("/{id}", operation_id="getNotificationsItem")
    async def get_notification(id: UUID, response: Response) -> Notification:
        async with database.session() as db:
            await page_snapshot(db)
            row = await db.get(Row, id)
            if row is None:
                raise HTTPException(404, "通知不存在")
            response.headers["ETag"] = _etag(row)
            item = (await _views(db, [row]))[0]
            if (
                item.target == "live"
                and item.object_id
                and item.resolved_at is None
                and row.incident_key
                and row.incident_key.startswith(PREFIX)
            ):
                response.headers["Cache-Control"] = "no-store"
                item.quality_issues = await editorial_detail(db, row.incident_key, item.object_id)
            return item

    async def mark(identifier: UUID, key: str, match: str, *, read: bool) -> Ack:
        scope = ("local", "notification.readState", digest(b"notification:key:" + key.encode()))
        checksum = digest(f"notification:{identifier}:{match}:{read}".encode())
        async with database.session_factory.begin() as db:
            claimed = await db.scalar(
                insert(ApiIdempotency)
                .values(
                    actor_scope=scope[0],
                    operation_id=scope[1],
                    idempotency_key=scope[2],
                    request_digest=checksum,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                    response_status=200,
                    response_body={"ok": True},
                )
                .on_conflict_do_nothing()
                .returning(ApiIdempotency.idempotency_key)
            )
            if not claimed:
                receipt = await db.get(ApiIdempotency, scope)
                if (
                    not receipt
                    or receipt.request_digest != checksum
                    or receipt.response_status != 200
                ):
                    raise HTTPException(409, "幂等键已用于其他请求")
                return Ack()
            row = await db.get(Row, identifier, with_for_update=True)
            if row is None:
                raise HTTPException(404, "通知不存在")
            if match != _etag(row):
                raise HTTPException(412, "通知已更新，请刷新后再操作")
            if (row.read_at is not None) != read:
                row.read_at = datetime.now(UTC) if read else None
                row.revision += 1
                await db.flush()
                await notify_change(db, row)
            return Ack()

    @router.post("/{id}/read", operation_id="readNotification", dependencies=writes)
    async def read_notification(id: UUID, key: Key, if_match: Match) -> Ack:
        return await mark(id, key, if_match, read=True)

    @router.post("/{id}/unread", operation_id="unreadNotification", dependencies=writes)
    async def unread_notification(id: UUID, key: Key, if_match: Match) -> Ack:
        return await mark(id, key, if_match, read=False)

    return router
