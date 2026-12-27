"""UI-029 通知已读快照。调用者负责会话、CSRF 和事务，回执只存引用与结果。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel, field_validator
from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import ApiIdempotency
from finintel.db.models import Notification as Row
from finintel.notices import notify_change

Filter = Literal["all", "active", "unread", "resolved"]
Digest = Callable[[bytes], str]


class NotificationReadItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    revision: int = Field(ge=1, strict=True)


class Selected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["selected"]
    filter: Filter
    items: list[NotificationReadItem] = Field(min_length=1, max_length=100)

    @field_validator("items")
    @classmethod
    def unique(cls, items: list[NotificationReadItem]) -> list[NotificationReadItem]:
        if len({item.id for item in items}) != len(items):
            raise ValueError("同一通知只能选择一次")
        return items


class AllUnread(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["all"]
    filter: Filter


class NotificationReadBatchRequest(
    RootModel[Annotated[Selected | AllUnread, Field(discriminator="mode")]]
):
    """只接受明确的筛选和模式。空选择不回退到全部。"""


class NotificationReadBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: UUID
    mode: Literal["selected", "all"]
    filter: Filter
    status: Literal["prepared", "applied"]
    total: int = Field(ge=0)
    updated: int = Field(ge=0)
    already_read: int = Field(ge=0)
    skipped_ids: list[UUID]
    expires_at: AwareDatetime


class _Snapshot(BaseModel):
    receipt: NotificationReadBatch
    # None 保留提交时已失效的选择，避免它稍后恰好进入筛选范围。
    targets: dict[UUID, int | None]


def matching_notices(selected: Filter) -> Select[Row]:
    query = select(Row)
    if selected == "active":
        return query.where(Row.incident_key.is_not(None), Row.resolved_at.is_(None))
    if selected == "resolved":
        return query.where(Row.resolved_at.is_not(None))
    if selected == "unread":
        return query.where(Row.read_at.is_(None))
    return query


def _scope(digest: Digest, key: str) -> tuple[str, str, str]:
    return "local", "notification.readBatch.v1", digest(b"notification:batch:" + key.encode())


async def _load(
    db: AsyncSession, digest: Digest, key: str, *, lock: bool = False
) -> tuple[ApiIdempotency, _Snapshot]:
    record = await db.get(ApiIdempotency, _scope(digest, key), with_for_update=lock)
    if record is None:
        raise HTTPException(404, "批次回执尚不可查，请核实结果")
    if record.expires_at <= datetime.now(UTC):
        raise HTTPException(409, "批次已过期，请刷新并重新确认范围")
    if record.response_status != 200 or not record.response_body:
        raise HTTPException(409, "未能核实批次，请刷新")
    return record, _Snapshot.model_validate(record.response_body)


async def batch_receipt(db: AsyncSession, digest: Digest, key: str) -> NotificationReadBatch:
    _, snapshot = await _load(db, digest, key)
    return snapshot.receipt


async def prepare_batch(
    db: AsyncSession, digest: Digest, key: str, request: NotificationReadBatchRequest
) -> NotificationReadBatch:
    actor, operation, hashed_key = _scope(digest, key)
    checksum = digest(request.model_dump_json().encode())
    record = await db.scalar(
        insert(ApiIdempotency)
        .values(
            actor_scope=actor,
            operation_id=operation,
            idempotency_key=hashed_key,
            request_digest=checksum,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        .on_conflict_do_nothing()
        .returning(ApiIdempotency)
    )
    if record is None:
        existing, snapshot = await _load(db, digest, key)
        if existing.request_digest != checksum:
            raise HTTPException(409, "幂等键已用于其他通知范围")
        return snapshot.receipt

    scope = request.root
    query = matching_notices(scope.filter).with_only_columns(Row.id, Row.revision)
    # 单条查询固定所有页的可见版本，不依赖可回填的发生时间或首屏游标。
    targets: dict[UUID, int | None]
    if scope.mode == "selected":
        found = await db.execute(query.where(Row.id.in_([item.id for item in scope.items])))
        versions = {uid: rev for uid, rev in found}
        targets = {
            item.id: item.revision if versions.get(item.id) == item.revision else None
            for item in scope.items
        }
    else:
        found = await db.execute(query.where(Row.read_at.is_(None)))
        targets = {uid: rev for uid, rev in found}
    receipt = NotificationReadBatch(
        batch_id=uuid4(),
        mode=scope.mode,
        filter=scope.filter,
        status="prepared",
        total=len(targets),
        updated=0,
        already_read=0,
        skipped_ids=[],
        expires_at=record.expires_at,
    )
    record.response_status = 200
    record.response_body = _Snapshot(receipt=receipt, targets=targets).model_dump(mode="json")
    return receipt


async def apply_batch(
    db: AsyncSession, digest: Digest, key: str, identifier: UUID
) -> NotificationReadBatch:
    record, snapshot = await _load(db, digest, key, lock=True)
    receipt = snapshot.receipt
    if receipt.batch_id != identifier:
        raise HTTPException(409, "批次与幂等键不匹配")
    if receipt.status == "applied":
        return receipt

    # 与巡检同序取锁。全部通知行锁到手后才写事件，避免反向等待 SSE 游标。
    targets = snapshot.targets
    skipped = set(targets)
    changed: list[Row] = []
    now = datetime.now(UTC)
    for ids in batched(sorted(uid for uid, rev in targets.items() if rev is not None), 500):
        rows = await db.scalars(
            matching_notices(receipt.filter)
            .where(Row.id.in_(ids))
            .order_by(Row.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for row in rows:
            if row.revision != targets[row.id]:
                continue
            skipped.remove(row.id)
            if row.read_at is not None:
                receipt.already_read += 1
            else:
                row.read_at = now
                row.revision += 1
                changed.append(row)
    receipt.status = "applied"
    receipt.updated = len(changed)
    receipt.skipped_ids = sorted(skipped)
    # 幂等重放只需结果，立即释放跨页版本明细。
    record.response_body = _Snapshot(receipt=receipt, targets={}).model_dump(mode="json")
    await db.flush()
    for row in changed:
        await notify_change(db, row)
    return receipt
