"""直播自动处理的全局默认值、博主覆盖及长期 Worker 准入。"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import DateTime, Select, Text, case, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.base import JsonObject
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

type Stage = Literal["asr", "correction", "reading", "timeline", "summary"]
Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,7})(\.[0-9]{1,8})?$")]
GLOBAL_KEY = "live.ai.global.v1"
CREATOR_PREFIX = "live.ai.creator.v1."
STAGES: dict[str, Stage] = {
    "live_segment.asr": "asr",
    "live_segment.correct": "correction",
    "transcript.reading_layout": "reading",
    "live.topics": "timeline",
    "live.summary": "summary",
}


class LiveAISettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    asr: bool
    correction: bool
    reading: bool
    timeline: bool = False
    summary: bool = False
    session_cny: Amount
    summary_reserve_cny: Amount = "0"
    day_cny: Amount
    month_cny: Amount

    @model_validator(mode="after")
    def validate_settings(self) -> Self:
        reserve = Decimal(self.summary_reserve_cny)
        if reserve and (not self.summary or reserve >= Decimal(self.session_cny)):
            raise ValueError("下播预留需要开启下播总结，且须小于单场预算")
        if not self.asr and (self.correction or self.reading or self.timeline or self.summary):
            raise ValueError("校对、分段、实时主题和总结需要先开启转写")
        if (
            self.asr
            and min(Decimal(self.session_cny), Decimal(self.day_cny), Decimal(self.month_cny)) <= 0
        ):
            raise ValueError("请设置正数单场、单日、单月预算")
        return self


OFF = LiveAISettings(
    asr=False, correction=False, reading=False, session_cny="0", day_cny="0", month_cny="0"
)


class GlobalLiveAI(BaseModel):
    revision: int
    settings: LiveAISettings


class CreatorLiveAI(BaseModel):
    revision: int
    global_policy: GlobalLiveAI
    custom: LiveAISettings | None


class CreatorLiveAIWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    global_revision: int = Field(ge=0)
    custom: LiveAISettings | None


class Policy(BaseModel):
    revision: int = Field(ge=0)
    settings: LiveAISettings | None
    since: dict[Stage, AwareDatetime]


@dataclass(frozen=True)
class Policies:
    base: Policy
    local: Policy
    local_updated_at: datetime | None

    def global_view(self) -> GlobalLiveAI:
        return GlobalLiveAI(revision=self.base.revision, settings=self.base.settings or OFF)

    def creator_view(self) -> CreatorLiveAI:
        return CreatorLiveAI(
            revision=self.local.revision,
            global_policy=self.global_view(),
            custom=self.local.settings,
        )

    def next_policy(
        self, settings: LiveAISettings | None, now: datetime, *, is_global: bool
    ) -> Policy:
        prior = self.base if is_global else self.local
        previous = prior.since
        if not is_global and prior.settings is None:
            # 恢复继承时的连续阶段保留原起点。全局此后重新启用的阶段以新起点为准。
            previous = {
                stage: prior.since.get(stage, start)
                if self.local_updated_at and start <= self.local_updated_at
                else start
                for stage, start in self.base.since.items()
            }
        effective = settings or self.base.settings or OFF
        return Policy(
            revision=prior.revision + 1,
            settings=settings,
            since={
                stage: previous.get(stage, now)
                for stage in STAGES.values()
                if getattr(effective, stage)
            },
        )


async def lock_policy(db: AsyncSession, creator_id: UUID | None) -> None:
    """全局写独占，博主写和预留共享全局锁，再按博主串行，包括首次写入。"""
    key = func.hashtextextended(GLOBAL_KEY, 0)
    if creator_id is None:
        await db.execute(select(func.pg_advisory_xact_lock(key)))
        return
    await db.execute(select(func.pg_advisory_xact_lock_shared(key)))
    owner = func.hashtextextended(CREATOR_PREFIX + str(creator_id), 0)
    await db.execute(select(func.pg_advisory_xact_lock(owner)))


async def read_policies(db: AsyncSession, creator_id: UUID | None = None) -> Policies:
    base = Policy(revision=0, settings=OFF, since={})
    local = Policy(revision=0, settings=None, since={})
    updated = None
    keys = [GLOBAL_KEY]
    if creator_id is not None:
        keys.append(CREATOR_PREFIX + str(creator_id))
    for key, value, at in await db.execute(
        select(Setting.key, Setting.value, Setting.updated_at).where(Setting.key.in_(keys))
    ):
        if key == GLOBAL_KEY:
            base = Policy.model_validate(value)
        else:
            local = Policy.model_validate(value)
            updated = at
    return Policies(base, local, updated)


async def save_policy(
    db: AsyncSession,
    creator_id: UUID | None,
    prior: Policies,
    settings: LiveAISettings | None,
) -> Policies:
    """调用方已按作用域加锁并核对版本。继承时仅保留切换时间、各阶段起点和版本。"""
    now = await db.scalar(select(func.clock_timestamp()))
    assert isinstance(now, datetime)
    policy = prior.next_policy(settings, now, is_global=creator_id is None)
    key = GLOBAL_KEY if creator_id is None else CREATOR_PREFIX + str(creator_id)
    values = {"value": policy.model_dump(mode="json"), "updated_at": now}
    await db.execute(
        insert(Setting)
        .values(key=key, **values)
        .on_conflict_do_update(index_elements=[Setting.key], set_=values)
    )
    db.add(
        AuditLog(
            actor="local",
            operation="global.live_ai" if creator_id is None else "creator.live_ai",
            object_id=creator_id,
            changes={
                **policy.model_dump(mode="json"),
                "global_revision": policy.revision if creator_id is None else prior.base.revision,
            },
        )
    )
    await db.flush()
    if creator_id is None:
        return Policies(policy, prior.local, prior.local_updated_at)
    return Policies(prior.base, policy, now)


def _eligible(stage: Stage) -> Select[UUID, str, JsonObject, int]:
    """扫描、单场核验和预留共用筛选条件，先排除未授权历史场次再分页。"""
    local = aliased(Setting)
    custom = local.value["settings"].astext.is_not(None)
    start = cast(Setting.value["since"][stage].astext, DateTime(timezone=True))
    # 上次切回继承之后如果全局重新启用，不能用博主原有起点回溯旧场次。
    since = case(
        (
            start <= local.updated_at,
            cast(local.value["since"][stage].astext, DateTime(timezone=True)),
        ),
        else_=start,
    )
    return (
        select(
            LiveSession.id,
            Setting.key,
            Setting.value,
            func.coalesce(local.value["revision"].as_integer(), 0),
        )
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .join(Content, Content.id == LiveSession.content_id)
        .outerjoin(local, local.key == CREATOR_PREFIX + cast(Creator.id, Text))
        .join(Setting, Setting.key == case((custom, local.key), else_=GLOBAL_KEY))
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
            LiveSession.room_id
            == case(
                (PlatformAccount.platform == "douyin", PlatformAccount.web_rid),
                else_=PlatformAccount.room_id,
            ),
            Setting.value["settings"][stage].as_boolean().is_(True),
            LiveSession.created_at >= since,
        )
    )


async def authorized_session(db: AsyncSession, content_id: UUID, stage: Stage) -> UUID | None:
    row = (
        await db.execute(_eligible(stage).where(LiveSession.content_id == content_id))
    ).one_or_none()
    return row[0] if row else None


async def eligible_page(
    db: AsyncSession, stage: Stage, after: UUID | None
) -> tuple[list[UUID], UUID | None]:
    query = _eligible(stage).with_only_columns(LiveSession.id)
    active = (await db.scalars(query.where(LiveSession.ended_at.is_(None)))).all()
    closed = query.where(LiveSession.ended_at.is_not(None))
    if after:
        closed = closed.where(LiveSession.id > after)
    rows = (await db.scalars(closed.order_by(LiveSession.id).limit(4))).all()
    return list(dict.fromkeys((*active, *rows))), rows[-1] if len(rows) == 4 else None


class Admission(BaseModel):
    creator_id: UUID
    creator_revision: int
    source: Literal["global", "creator"]
    revision: int
    settings: LiveAISettings


def budget_limit(
    settings: LiveAISettings,
    used: tuple[Decimal | None, ...],
    amount: Decimal,
    *,
    other_stages: Decimal | None = None,
) -> str | None:
    for label, spent, cap in zip(
        ("session", "day", "month"),
        used,
        (settings.session_cny, settings.day_cny, settings.month_cny),
        strict=True,
    ):
        if (spent or 0) + amount > Decimal(cap):
            return f"creator_{label}_limit"
    if other_stages is not None and other_stages + amount > (
        Decimal(settings.session_cny) - Decimal(settings.summary_reserve_cny)
    ):
        return "creator_summary_reserve"
    return None


async def check_creator_budget(
    db: AsyncSession, content_id: UUID, kind: str, amount: Decimal, day: UUID, month: UUID
) -> str | Admission:
    creator_id = await db.scalar(
        select(LiveSession.creator_id).where(LiveSession.content_id == content_id)
    )
    if creator_id is None:
        return "creator_ai_disabled"
    await lock_policy(db, creator_id)
    row = (
        await db.execute(
            _eligible(STAGES[kind]).where(
                LiveSession.content_id == content_id, LiveSession.creator_id == creator_id
            )
        )
    ).one_or_none()
    if not row:
        return "creator_ai_disabled"
    policy = Policy.model_validate(row[2])
    assert policy.settings is not None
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
                total.filter(Task.content_id == content_id, Task.kind != "live.summary"),
            )
            .select_from(reservation)
            .join(AgentRun, AgentRun.id == reservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .join(LiveSession, LiveSession.content_id == Task.content_id)
            .where(
                LiveSession.creator_id == creator_id,
                Task.kind.in_((*STAGES, "live.analysis")),
                reservation.state != "released",
                (Task.content_id == content_id)
                | (reservation.day_budget_id == day)
                | (reservation.month_budget_id == month),
            )
        )
    ).one()
    # 重建与总结共用 live.summary。已用于总结的部分不再重复扣作预留。
    other_stages = None if kind == "live.summary" else used[3] or Decimal(0)
    if reason := budget_limit(policy.settings, tuple(used[:3]), amount, other_stages=other_stages):
        return reason
    return Admission(
        creator_id=creator_id,
        creator_revision=row[3],
        source="global" if row[1] == GLOBAL_KEY else "creator",
        revision=policy.revision,
        settings=policy.settings,
    )
