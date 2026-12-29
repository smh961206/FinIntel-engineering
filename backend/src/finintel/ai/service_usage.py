"""设置中心只读统计。金额沿用结算流水，未决预留只统计笔数。"""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from finintel.ai.service_policy import MoneyText, registered_provider_join
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    ProviderConfig,
    Report,
    UsageLedger,
    UsageReservation,
)
from finintel.history import visible
from finintel.runtime.ledger_usage import COST_KINDS, cost_sources, reservation_runs
from finintel.runtime.models import CostSource

UsagePurpose = Literal["business", "evaluation", "unclassified"]
UsageGrouping = Literal["model", "creator", "content", "stage", "attempt", "day"]
GROUP_LIMIT = 30


class ServiceActivity(BaseModel):
    registration_id: UUID
    pending: int
    unknown: int
    last_success_at: datetime | None


async def service_activity(db: AsyncSession) -> list[ServiceActivity]:
    """单独核验直接调用。合并流水、工具费用和人工核账不能证明模型调用成功。"""
    state = UsageReservation.state
    confirmed = (
        select(UsageLedger.reservation_id, UsageLedger.provider)
        .where(
            UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
            UsageLedger.quality.in_(("reported", "estimated")),
        )
        .distinct()
        .subquery()
    )
    rows = await db.execute(
        select(
            ProviderConfig.id.label("registration_id"),
            func.count().filter(state.in_(("reserved", "submitted"))).label("pending"),
            func.count().filter(state == "unknown").label("unknown"),
            func.max(AgentRun.finished_at)
            .filter(
                state == "settled",
                AgentRun.state == "VALIDATED",
                UsageReservation.tool_call_id.is_(None),
                confirmed.c.reservation_id.is_not(None),
            )
            .label("last_success_at"),
        )
        .select_from(reservation_runs())
        .join(ProviderConfig, registered_provider_join())
        .outerjoin(
            confirmed,
            (confirmed.c.reservation_id == UsageReservation.id)
            & (confirmed.c.provider == ProviderConfig.provider),
        )
        .where(
            ProviderConfig.provider != "fake",
            AgentRun.model_snapshot["simulated"].as_boolean().is_not(True),
            state != "released",
        )
        .group_by(ProviderConfig.id)
    )
    return [ServiceActivity.model_validate(row) for row in rows.mappings()]


class AudioHourlyCost(BaseModel):
    report_revision: int
    audio_seconds: Decimal
    amount: MoneyText
    partial: bool


class UsageTotal(BaseModel):
    audio_hourly_cost: AudioHourlyCost | None = None
    purpose: UsagePurpose
    currency: str
    group_id: str | None = None
    group_name: str | None = None
    calls: int
    settled: int
    pending: int
    unknown: int
    amount: MoneyText | None
    tokens: int | None
    audio_seconds: Decimal | None
    cache_hit_tokens: int | None
    cache_miss_tokens: int | None
    cost_sources: list[CostSource]


async def usage_totals(
    db: AsyncSession, filtered: Subquery, group_by: UsageGrouping | None = None
) -> list[UsageTotal]:
    """传入游标之前的同一条筛选。名称相同的不同博主、场次仍分开。"""
    c = filtered.c
    dimensions = [c.purpose, c.currency]
    if group_by:
        dimensions.extend((c.group_id, c.group_name))
    settled = c.state == "settled"
    money = func.sum(c.actual_amount).filter(settled)
    query = select(
        *dimensions,
        func.count().label("calls"),
        func.count().filter(settled).label("settled"),
        func.count().filter(c.state.in_(("reserved", "submitted"))).label("pending"),
        func.count().filter(c.state == "unknown").label("unknown"),
        money.label("amount"),
        *(
            func.sum(c[key]).filter(settled).label(key)
            for key in ("tokens", "audio_seconds", "cache_hit_tokens", "cache_miss_tokens")
        ),
        *(func.sum(c["cost_" + kind]).filter(settled).label("cost_" + kind) for kind in COST_KINDS),
    ).group_by(*dimensions)
    if group_by == "day":
        query = query.order_by(c.group_id.desc(), c.currency, c.purpose).limit(GROUP_LIMIT + 1)
    elif group_by:
        query = query.order_by(
            c.currency,
            money.desc().nulls_last(),
            c.purpose,
            c.group_id,
            c.group_name,
        ).limit(GROUP_LIMIT + 1)
    else:
        query = query.order_by(c.currency, c.purpose)
    rows = await db.execute(query)
    return [
        UsageTotal.model_validate({**row, "cost_sources": cost_sources(row)})
        for row in rows.mappings()
    ]


async def include_audio_hourly_cost(db: AsyncSession, groups: list[UsageTotal]) -> None:
    """只查这一页可见的业务内容。整场冻结音轨已合并重叠、扣除缺口，不累加 ASR 调用。"""
    eligible = [
        row
        for row in groups
        if row.purpose == "business"
        and row.group_id
        and row.amount is not None
        and not row.pending
        and not row.unknown
    ]
    if not eligible:
        return
    content_ids = {UUID(row.group_id) for row in eligible if row.group_id}
    payload = DocumentVersion.payload
    coverage = payload["coverage"]
    results = await db.execute(
        select(
            LiveSession.content_id,
            DocumentVersion.revision,
            coverage["audio_ms"].label("audio_ms"),
            coverage["duration_ms"].label("duration_ms"),
            coverage["partial"].label("partial"),
        )
        .join_from(LiveSession, Report, Report.content_id == LiveSession.content_id)
        .join(Document, Document.id == Report.document_id)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(
            LiveSession.content_id.in_(content_ids),
            visible("live", LiveSession.id),
            Report.kind == "live_transcript",
            Report.report_key == "transcript_final_v1:" + cast(LiveSession.id, Text),
            Document.content_id == LiveSession.content_id,
            Document.kind == "report",
            Document.state == "active",
            DocumentVersion.document_id == Document.id,
            DocumentVersion.origin == "ai",
            DocumentVersion.schema_version == "transcript_final_v1",
            payload["simulated"] == func.to_jsonb(False),
            payload["view"]["simulated"] == func.to_jsonb(False),
            coverage["session_id"].astext == cast(LiveSession.id, Text),
            coverage["content_id"].astext == cast(LiveSession.content_id, Text),
        )
    )
    by_content = {str(row.content_id): row for row in results}
    for group in eligible:
        evidence = by_content.get(group.group_id or "")
        if evidence is None or group.amount is None:
            continue
        audio, duration = evidence.audio_ms, evidence.duration_ms
        if (
            type(audio) is not int
            or type(duration) is not int
            or not 0 < audio <= duration
            or type(evidence.partial) is not bool
        ):
            continue
        with localcontext() as ctx:
            ctx.prec = 44
            hourly = (group.amount * 3600000 / audio).quantize(Decimal("0.00000001"))
        group.audio_hourly_cost = AudioHourlyCost(
            report_revision=evidence.revision,
            audio_seconds=Decimal(audio) / 1000,
            amount=hourly,
            partial=evidence.partial,
        )
