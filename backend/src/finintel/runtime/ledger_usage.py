"""费用查询共用的逐行用量；缓存分类已包含在输入中。"""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Numeric,
    RowMapping,
    Select,
    SQLColumnExpression,
    case,
    cast,
    exists,
    func,
    or_,
    outerjoin,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Join

from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    ProviderConfig,
    TaskAttempt,
    ToolCall,
    UsageLedger,
    UsageReservation,
)
from finintel.runtime.models import CostKind, CostSource

_usage = UsageLedger.usage


def ledger_token_count(key: str) -> ColumnElement[int]:
    value = _usage[key].astext
    return case((value.regexp_match("^[0-9]{1,15}$"), cast(value, BigInteger)))


def ledger_tokens() -> ColumnElement[int]:
    inputs = ledger_token_count("input_tokens")
    outputs = ledger_token_count("output_tokens")
    # ASR 回执包含默认的零 Token，对账调整可能没有任何用量。
    return case(
        (
            inputs.is_not(None) | outputs.is_not(None),
            func.coalesce(inputs, 0) + func.coalesce(outputs, 0),
        )
    )


def ledger_audio_seconds() -> ColumnElement[Decimal]:
    value = _usage["audio_seconds"].astext
    return case((value.regexp_match(r"^[0-9]+(\.[0-9]+)?$"), cast(value, Numeric)))


COST_KINDS: tuple[CostKind, ...] = ("manual_upper_bound", "estimated", "reported", "reconciled")


def reservation_runs() -> Join:
    """预留优先沿直接调用归属，工具预留沿上游调用归属。"""
    return outerjoin(UsageReservation, ToolCall, ToolCall.id == UsageReservation.tool_call_id).join(
        AgentRun, AgentRun.id == func.coalesce(UsageReservation.agent_run_id, ToolCall.agent_run_id)
    )


def ledger_source() -> ColumnElement[str]:
    """上限核账仍是估算，其余核账调整保留原来源。"""
    upper = or_(
        _usage["basis"].astext == "reserved_upper_bound",
        UsageLedger.pricing_snapshot["basis"].astext == "reservation_estimated_upper_bound",
    )
    return case(
        ((UsageLedger.quality == "reconciled") & upper, "manual_upper_bound"),
        else_=UsageLedger.quality,
    )


def cost_columns(
    amount: SQLColumnExpression[Decimal] = UsageLedger.budget_amount,
    source: SQLColumnExpression[str] | None = None,
) -> tuple[ColumnElement[Decimal], ...]:
    """调用方按账本币种分组，缺失与零值分开。"""
    if source is None:
        source = ledger_source()
    return tuple(
        func.sum(amount).filter(source == kind).label("cost_" + kind) for kind in COST_KINDS
    )


def cost_sources(row: RowMapping) -> list[CostSource]:
    return [
        CostSource(source=kind, amount=format(value, "f"))
        for kind in COST_KINDS
        if (value := row["cost_" + kind]) is not None
    ]


class SettlementPeriod(BaseModel):
    period: Literal["day", "month"]
    currency: str
    amount: str
    tokens: int | None
    audio_seconds: Decimal | None
    cost_sources: list[CostSource]


async def settlement_periods(
    session: AsyncSession, currency: str | None = None
) -> list[SettlementPeriod]:
    """全局快照只需当前币种，管理页同时读取各币种的入账依据。"""
    now = func.current_timestamp()
    today = func.date_trunc("day", now, "Asia/Shanghai")
    month = func.date_trunc("month", now, "Asia/Shanghai")
    is_today = UsageLedger.created_at >= today
    spent = func.sum(UsageLedger.budget_amount)
    tokens = func.sum(ledger_tokens())
    audio = func.sum(ledger_audio_seconds())
    query = (
        select(
            UsageLedger.budget_currency.label("currency"),
            spent.filter(is_today).label("day_amount"),
            spent.label("month_amount"),
            tokens.filter(is_today).label("day_tokens"),
            tokens.label("month_tokens"),
            audio.filter(is_today).label("day_audio"),
            audio.label("month_audio"),
        )
        .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
        .where(
            UsageReservation.state == "settled",
            UsageLedger.created_at >= month,
            UsageLedger.created_at <= now,
            _usage["real_supplier_spend"].as_boolean().is_(True),
        )
        .group_by(UsageLedger.budget_currency)
        .order_by(UsageLedger.budget_currency)
    )
    if currency is not None:
        query = query.where(UsageLedger.budget_currency == currency)
    else:
        source = ledger_source()
        for kind in COST_KINDS:
            query = query.add_columns(
                spent.filter(is_today, source == kind).label("day_" + kind),
                spent.filter(source == kind).label("month_" + kind),
            )
    results = []
    for row in (await session.execute(query)).mappings():
        for period in ("day", "month"):
            sources = [
                CostSource(source=kind, amount=format(value, "f"))
                for kind in COST_KINDS
                if (value := row.get(period + "_" + kind)) is not None
            ]
            results.append(
                SettlementPeriod(
                    period=period,
                    currency=row["currency"],
                    amount=format(row[period + "_amount"] or Decimal("0.00"), "f"),
                    tokens=row[period + "_tokens"],
                    audio_seconds=row[period + "_audio"],
                    cost_sources=sources,
                )
            )
    return results


def registered_bill_targets() -> Select[UUID, UUID]:
    """任务筛选和账单入口共用真实调用的可见性及归属。"""
    from finintel.ai.service_policy import registered_provider_join

    real = exists().where(
        UsageLedger.reservation_id == UsageReservation.id,
        UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
    )
    return (
        select(UsageReservation.id, TaskAttempt.task_id)
        .select_from(reservation_runs())
        .join(BudgetPeriod, BudgetPeriod.id == UsageReservation.day_budget_id)
        .join(ProviderConfig, registered_provider_join())
        .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            ProviderConfig.provider != "fake",
            AgentRun.model_snapshot["simulated"].as_boolean().is_not(True),
            or_(UsageReservation.state != "settled", real),
        )
    )


async def bill_targets(
    db: AsyncSession, ids: set[UUID], legacy_tasks: set[UUID]
) -> dict[UUID, UUID | None]:
    """按页验证账单入口，与服务管理中心共用调用归属及登记范围。"""
    if not ids and not legacy_tasks:
        return {}
    rows = await db.execute(
        registered_bill_targets().where(
            or_(UsageReservation.id.in_(ids), TaskAttempt.task_id.in_(legacy_tasks))
        )
    )
    return {reservation: task for reservation, task in rows}
