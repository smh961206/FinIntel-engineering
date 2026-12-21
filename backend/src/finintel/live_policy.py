"""按平台账号保存长期 AI 授权。录制和平台监控不读取该设置。"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import DateTime, Select, Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    AuditLog,
    Content,
    Creator,
    LiveSession,
    PlatformAccount,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)

type Stage = Literal["asr", "correction", "reading"]
Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,7})(\.[0-9]{1,8})?$")]
PREFIX = "live.ai.account.v1."
STAGES: dict[str, Stage] = {
    "live_segment.asr": "asr",
    "live_segment.correct": "correction",
    "transcript.reading_layout": "reading",
}


class AccountLiveAI(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    asr: bool
    correction: bool
    reading: bool
    session_cny: Amount
    day_cny: Amount
    month_cny: Amount

    @model_validator(mode="after")
    def validate_settings(self) -> Self:
        if not self.asr and (self.correction or self.reading):
            raise ValueError("校对与分段需要先开启转写")
        if (
            self.asr
            and min(Decimal(self.session_cny), Decimal(self.day_cny), Decimal(self.month_cny)) <= 0
        ):
            raise ValueError("请设置正数单场、单日、单月预算")
        return self


class Policy(BaseModel):
    settings: AccountLiveAI
    creator_id: UUID
    platform: str
    external_uid: str
    platform_user_id: str | None
    room: str | None
    since: dict[Stage, AwareDatetime]

    def matches(self, account: PlatformAccount) -> bool:
        return (
            account.creator_id,
            account.platform,
            account.external_uid,
            account.platform_user_id,
            room_id(account),
        ) == (
            self.creator_id,
            self.platform,
            self.external_uid,
            self.platform_user_id,
            self.room,
        )


def room_id(account: PlatformAccount) -> str | None:
    return account.web_rid if account.platform == "douyin" else account.room_id


async def save_policy(db: AsyncSession, account: PlatformAccount, value: AccountLiveAI) -> None:
    # 调用方已锁定账号。预算修改不修改房间核验版本，另用策略版本防止旧页面覆盖。
    key = PREFIX + str(account.id)
    row = await db.scalar(select(Setting).where(Setting.key == key).with_for_update())
    prior = Policy.model_validate(row.value) if row else None
    if value.revision != (prior.settings.revision if prior else 0):
        raise ValueError("自动处理设置已更新，请刷新后重试")
    if value.asr and (account.room_binding_state != "VERIFIED" or not room_id(account)):
        raise ValueError("请先核验直播间")
    now = await db.scalar(select(func.clock_timestamp()))
    assert isinstance(now, datetime)
    previous = prior.since if prior and prior.matches(account) else {}
    policy = Policy(
        settings=value.model_copy(update={"revision": value.revision + 1}),
        creator_id=account.creator_id,
        platform=account.platform,
        external_uid=account.external_uid,
        platform_user_id=account.platform_user_id,
        room=room_id(account),
        since={
            stage: previous.get(stage, now) for stage in STAGES.values() if getattr(value, stage)
        },
    )
    if row is None:
        row = Setting(key=key)
        db.add(row)
    row.value = policy.model_dump(mode="json")
    row.updated_at = now
    db.add(
        AuditLog(
            actor="local",
            operation="account.live_ai",
            object_id=account.id,
            changes=policy.settings.model_dump(mode="json"),
        )
    )
    await db.flush()


async def policies(db: AsyncSession, accounts: list[PlatformAccount]) -> dict[UUID, AccountLiveAI]:
    by_key = {PREFIX + str(a.id): a for a in accounts}
    if not by_key:
        return {}
    result = {}
    for row in await db.scalars(select(Setting).where(Setting.key.in_(by_key))):
        account = by_key[row.key]
        policy = Policy.model_validate(row.value)
        result[account.id] = (
            policy.settings
            if policy.matches(account)
            else policy.settings.model_copy(
                update={"asr": False, "correction": False, "reading": False}
            )
        )
    return result


def _eligible() -> Select[LiveSession, PlatformAccount, Setting]:
    return (
        select(LiveSession, PlatformAccount, Setting)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .join(Content, Content.id == LiveSession.content_id)
        .join(Setting, Setting.key == PREFIX + cast(PlatformAccount.id, Text))
        .where(
            Creator.active,
            Creator.archived_at.is_(None),
            PlatformAccount.archived_at.is_(None),
            LiveSession.creator_id == Creator.id,
            Content.creator_id == Creator.id,
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            PlatformAccount.room_binding_state == "VERIFIED",
            PlatformAccount.live_enabled,
        )
    )


def permitted(
    live: LiveSession, account: PlatformAccount, setting: Setting, stage: Stage
) -> AccountLiveAI | None:
    policy = Policy.model_validate(setting.value)
    since = policy.since.get(stage)
    if (
        since is None
        or live.created_at < since
        or not policy.matches(account)
        or live.room_id != policy.room
        or not getattr(policy.settings, stage)
    ):
        return None
    return policy.settings


async def authorized_session(db: AsyncSession, content_id: UUID, stage: Stage) -> UUID | None:
    row = (await db.execute(_eligible().where(LiveSession.content_id == content_id))).one_or_none()
    if row and permitted(row[0], row[1], row[2], stage):
        return row[0].id
    return None


async def eligible_page(
    db: AsyncSession, stage: Stage, after: UUID | None
) -> tuple[list[UUID], UUID | None]:
    # 活动场次每轮优先处理。历史补偿独立翻页，避免历史库膨胀拖慢新直播。
    query = _eligible().where(
        Setting.value["settings"][stage].as_boolean().is_(True),
        LiveSession.created_at
        >= cast(Setting.value["since"][stage].astext, DateTime(timezone=True)),
    )
    active = (await db.execute(query.where(LiveSession.ended_at.is_(None)))).all()
    closed = query.where(LiveSession.ended_at.is_not(None))
    if after:
        closed = closed.where(LiveSession.id > after)
    rows = (await db.execute(closed.order_by(LiveSession.id).limit(4))).all()
    sessions = {r[0].id: None for r in (*active, *rows) if permitted(r[0], r[1], r[2], stage)}
    return list(sessions), rows[-1][0].id if len(rows) == 4 else None


async def check_account_budget(
    db: AsyncSession, content_id: UUID, kind: str, amount: Decimal, day: UUID, month: UUID
) -> str | AccountLiveAI:
    row = (
        await db.execute(
            _eligible().where(LiveSession.content_id == content_id).with_for_update(of=Setting)
        )
    ).one_or_none()
    if not row or not (policy := permitted(row[0], row[1], row[2], STAGES[kind])):
        return "account_ai_disabled"
    reservation = UsageReservation
    actual = (
        select(func.sum(UsageLedger.budget_amount))
        .where(UsageLedger.reservation_id == reservation.id)
        .correlate(reservation)
        .scalar_subquery()
    )
    total = func.sum(func.greatest(reservation.estimated_amount, func.coalesce(actual, 0)))
    used = (
        await db.execute(
            select(
                total.filter(Task.content_id == content_id),
                total.filter(reservation.day_budget_id == day),
                total.filter(reservation.month_budget_id == month),
            )
            .select_from(reservation)
            .join(AgentRun, AgentRun.id == reservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .join(LiveSession, LiveSession.content_id == Task.content_id)
            .where(
                LiveSession.account_id == row[0].account_id,
                Task.kind.in_(STAGES),
                reservation.state != "released",
                (Task.content_id == content_id)
                | (reservation.day_budget_id == day)
                | (reservation.month_budget_id == month),
            )
        )
    ).one()
    for label, spent, cap in zip(
        ("session", "day", "month"),
        used,
        (policy.session_cny, policy.day_cny, policy.month_cny),
        strict=True,
    ):
        if (spent or 0) + amount > Decimal(cap):
            return f"account_{label}_limit"
    return policy
