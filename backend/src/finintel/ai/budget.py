"""Atomic day/month AI budget admission and append-only usage settlement."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import AIError
from finintel.ai.service_policy import external_admission, policies_lock, read_policy
from finintel.db.invariants import release_unsubmitted_reservation, reserve_budget
from finintel.db.models import (
    AgentRun,
    AuditLog,
    BudgetPeriod,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.live_policy import check_creator_budget

BUSINESS_TIMEZONE = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    daily_limit: Decimal
    monthly_limit: Decimal
    currency: str

    def __post_init__(self) -> None:
        if self.daily_limit < 0 or self.monthly_limit < 0:
            raise ValueError("budget limits cannot be negative")
        if self.daily_limit > self.monthly_limit:
            raise ValueError("daily limit cannot exceed monthly limit")
        if len(self.currency) != 3 or not self.currency.isalpha():
            raise ValueError("budget currency must be a three-letter code")


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    id: uuid.UUID
    request_key: str
    estimated_amount: Decimal
    currency: str
    state: str


@dataclass(frozen=True, slots=True)
class BudgetWaiting:
    day_available: Decimal
    month_available: Decimal
    requested_amount: Decimal
    currency: str
    reason: str


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    currency: str
    day_limit: Decimal
    day_reserved: Decimal
    day_spent: Decimal
    month_limit: Decimal
    month_reserved: Decimal
    month_spent: Decimal

    @property
    def day_available(self) -> Decimal:
        return self.day_limit - self.day_reserved - self.day_spent

    @property
    def month_available(self) -> Decimal:
        return self.month_limit - self.month_reserved - self.month_spent


class BudgetError(AIError):
    code = "BUDGET_STATE_INVALID"


class BudgetService:
    """Shared PostgreSQL gate used by all workers and provider calls."""

    def __init__(self, database: Database, limits: BudgetLimits) -> None:
        self.database = database
        self.limits = limits
        self.account_mode = False

    async def snapshot(self, *, at: datetime | None = None) -> BudgetSnapshot:
        moment = _aware(at)
        async with UnitOfWork(self.database.session_factory) as uow:
            day, month = await self._ensure_periods(uow.session, at=moment)
            snapshot = _snapshot(day, month)
            await uow.commit()
            return snapshot

    async def reserve(
        self,
        *,
        request_key: str,
        amount: Decimal,
        agent_run_id: uuid.UUID | None = None,
        tool_call_id: uuid.UUID | None = None,
        at: datetime | None = None,
        asr_content_cap: tuple[uuid.UUID, Decimal | None] | None = None,
        correction_content_cap: tuple[uuid.UUID, Decimal, int] | None = None,
        analysis_content_cap: tuple[uuid.UUID, Decimal, int] | None = None,
        reading_content_cap: tuple[uuid.UUID, Decimal, int] | None = None,
    ) -> BudgetReservation | BudgetWaiting:
        if not request_key:
            raise ValueError("budget request_key is required")
        if not amount.is_finite() or amount < 0:
            raise ValueError("budget reservation must be a finite non-negative Decimal")
        moment = _aware(at)
        scopes = [
            scope
            for scope in (
                asr_content_cap,
                correction_content_cap,
                reading_content_cap,
                analysis_content_cap,
            )
            if scope is not None
        ]
        if len(scopes) > 1:
            raise ValueError("不能混用不同阶段的试用额度")
        scope = (
            asr_content_cap or correction_content_cap or reading_content_cap or analysis_content_cap
        )
        kind = (
            "live.analysis"
            if analysis_content_cap
            else "live_segment.asr"
            if asr_content_cap
            else "transcript.reading_layout"
            if reading_content_cap
            else "live_segment.correct"
        )
        call_cap = correction_content_cap or reading_content_cap or analysis_content_cap
        # 提示词 A/B 的真实调用与原场次校对或排版共用授权额度。
        scope_kinds = (
            (kind, "prompt.test.correction")
            if correction_content_cap
            else (kind, "prompt.test.reading")
            if reading_content_cap
            else ("live.analysis", "live.topics", "live.summary")
            if analysis_content_cap
            else (kind,)
        )
        async with UnitOfWork(self.database.session_factory) as uow:
            if scope is not None:
                content_id, cap = scope[:2]
                if (
                    agent_run_id is None
                    or (cap is None and not (self.account_mode and asr_content_cap))
                    or (cap is not None and (not cap.is_finite() or cap <= 0))
                ):
                    raise ValueError("场次试用预算无效")
                owner = (
                    await uow.session.execute(
                        select(Task.content_id, Task.kind)
                        .join(TaskAttempt, TaskAttempt.task_id == Task.id)
                        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
                        .where(AgentRun.id == agent_run_id, Task.kind.in_(scope_kinds))
                    )
                ).one_or_none()
                if owner and analysis_content_cap:
                    if (owner[1] in ("live.topics", "live.summary")) != self.account_mode:
                        raise ValueError("分析授权范围不匹配")
                    kind = owner[1]
                if not owner or owner[0] != content_id:
                    raise ValueError("场次试用预算与任务归属不一致")
                await uow.session.execute(
                    select(func.pg_advisory_xact_lock(func.hashtextextended(str(content_id), 0)))
                )
            existing = await uow.session.scalar(
                select(UsageReservation).where(UsageReservation.request_key == request_key)
            )
            if existing is not None:
                if existing.estimated_amount != amount:
                    raise BudgetError("request key was reused with a different reserved amount")
                day = await uow.session.get(BudgetPeriod, existing.day_budget_id)
                await uow.commit()
                assert day is not None
                return _reservation(existing, day.currency)

            admission = await external_admission(uow.session, agent_run_id)
            day, month = await self._ensure_periods(uow.session, at=moment)
            if admission is not None:
                reason = admission.blocked_reason
                if self.limits.currency != "CNY" and (
                    admission.daily_limit is not None or admission.monthly_limit is not None
                ):
                    reason = "external_budget_currency_mismatch"
                if reason is not None:
                    snapshot = _snapshot(day, month)
                    await uow.commit()
                    return BudgetWaiting(
                        max(Decimal(0), snapshot.day_available),
                        max(Decimal(0), snapshot.month_available),
                        amount,
                        self.limits.currency,
                        reason,
                    )
            creator_snapshot = None
            if scope is not None:
                content_id, cap = scope[:2]
                if self.account_mode:
                    decision = await check_creator_budget(
                        uow.session, content_id, kind, amount, day.id, month.id
                    )
                    if isinstance(decision, str):
                        snapshot = _snapshot(day, month)
                        await uow.commit()
                        return BudgetWaiting(
                            max(Decimal(0), snapshot.day_available),
                            max(Decimal(0), snapshot.month_available),
                            amount,
                            self.limits.currency,
                            decision,
                        )
                    creator_snapshot = decision.model_dump(mode="json")
                # 按整场次累计预留上界，跨日/月与未知费用均不能增加授权额度。
                total, calls = (
                    await uow.session.execute(
                        select(
                            func.coalesce(
                                func.sum(UsageReservation.estimated_amount).filter(
                                    UsageReservation.state.in_(
                                        ("reserved", "submitted", "unknown", "settled")
                                    )
                                ),
                                0,
                            ),
                            func.count(UsageReservation.id),
                        )
                        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                        .join(Task, Task.id == TaskAttempt.task_id)
                        .where(
                            Task.kind.in_(scope_kinds),
                            Task.content_id == content_id,
                        )
                    )
                ).one()
                assert total is not None
                if (cap is not None and total + amount > cap) or (
                    call_cap is not None and calls >= call_cap[2]
                ):
                    snapshot = _snapshot(day, month)
                    await uow.commit()
                    return BudgetWaiting(
                        max(Decimal(0), snapshot.day_available),
                        max(Decimal(0), snapshot.month_available),
                        amount,
                        self.limits.currency,
                        "analysis_pilot_limit"
                        if analysis_content_cap
                        else "asr_pilot_limit"
                        if asr_content_cap
                        else "reading_layout_pilot_limit"
                        if reading_content_cap
                        else "correction_pilot_limit",
                    )
            reservation = await reserve_budget(
                uow.session,
                request_key=request_key,
                day_budget_id=day.id,
                month_budget_id=month.id,
                amount=amount,
                currency=self.limits.currency,
                daily_cap=admission.daily_limit if admission is not None else None,
                monthly_cap=admission.monthly_limit if admission is not None else None,
            )
            if reservation is None:
                snapshot = _snapshot(day, month)
                day_available = snapshot.day_available
                month_available = snapshot.month_available
                if admission is not None and admission.daily_limit is not None:
                    day_available = min(
                        day_available,
                        admission.daily_limit - snapshot.day_reserved - snapshot.day_spent,
                    )
                if admission is not None and admission.monthly_limit is not None:
                    month_available = min(
                        month_available,
                        admission.monthly_limit - snapshot.month_reserved - snapshot.month_spent,
                    )
                awaiting = BudgetWaiting(
                    day_available=max(Decimal("0"), day_available),
                    month_available=max(Decimal("0"), month_available),
                    requested_amount=amount,
                    currency=self.limits.currency,
                    reason=("system_day_limit" if day_available < amount else "system_month_limit")
                    if self.account_mode
                    else "daily_or_monthly_limit",
                )
                await uow.commit()
                return awaiting
            reservation.agent_run_id = agent_run_id
            reservation.tool_call_id = tool_call_id
            await uow.flush()
            if creator_snapshot is not None:
                uow.session.add(
                    AuditLog(
                        actor="worker",
                        operation="creator.live_ai_admitted",
                        object_id=reservation.id,
                        changes=creator_snapshot,
                    )
                )
            if admission is not None:
                uow.session.add(
                    AuditLog(
                        actor="worker",
                        operation="external_services.admitted",
                        object_id=reservation.id,
                        changes={"policy_revision": admission.revision},
                    )
                )
            result = _reservation(reservation, self.limits.currency)
            await uow.commit()
            return result

    async def mark_submitted(self, reservation_id: uuid.UUID) -> BudgetReservation:
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation, day = await self._lock_reservation(uow.session, reservation_id)
            if reservation.state != "reserved":
                raise BudgetError(
                    f"only reserved requests can be submitted; found {reservation.state}"
                )
            reservation.state = "submitted"
            await uow.flush()
            result = _reservation(reservation, day.currency)
            await uow.commit()
            return result

    async def release_before_send(self, reservation_id: uuid.UUID) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            await release_unsubmitted_reservation(uow.session, reservation_id)
            await uow.commit()

    async def release_confirmed_not_sent(self, reservation_id: uuid.UUID) -> None:
        """Release a submitted request only when the adapter proves nothing was sent."""
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation = await uow.session.scalar(
                select(UsageReservation)
                .where(UsageReservation.id == reservation_id)
                .with_for_update()
            )
            if reservation is None:
                raise BudgetError("usage reservation does not exist")
            if reservation.state != "submitted":
                raise BudgetError(
                    f"only a submitted request may be confirmed unsent; found {reservation.state}"
                )
            reservation.state = "reserved"
            await uow.flush()
            await release_unsubmitted_reservation(uow.session, reservation.id)
            await uow.commit()

    async def mark_unknown(self, reservation_id: uuid.UUID) -> BudgetReservation:
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation, day = await self._lock_reservation(uow.session, reservation_id)
            if reservation.state != "submitted":
                raise BudgetError(
                    f"only submitted requests can become unknown; found {reservation.state}"
                )
            reservation.state = "unknown"
            await uow.flush()
            result = _reservation(reservation, day.currency)
            await uow.commit()
            return result

    async def settle(
        self,
        reservation_id: uuid.UUID,
        *,
        actual_amount: Decimal,
        provider: str,
        provider_request_id: str | None,
        pricing_snapshot: dict[str, object],
        usage: dict[str, object],
        simulated: bool,
        quality: str = "reported",
    ) -> UsageLedger:
        return await self._settle(
            reservation_id,
            actual_amount=actual_amount,
            provider=provider,
            provider_request_id=provider_request_id,
            pricing_snapshot=pricing_snapshot,
            usage={**usage, "simulated": simulated, "real_supplier_spend": not simulated},
            simulated=simulated,
            quality=quality,
            allow_unknown=False,
        )

    async def reconcile_unknown(
        self,
        reservation_id: uuid.UUID,
        *,
        actual_amount: Decimal,
        provider: str,
        provider_request_id: str | None,
        pricing_snapshot: dict[str, object],
        usage: dict[str, object],
        simulated: bool,
    ) -> UsageLedger:
        return await self._settle(
            reservation_id,
            actual_amount=actual_amount,
            provider=provider,
            provider_request_id=provider_request_id,
            pricing_snapshot=pricing_snapshot,
            usage={**usage, "simulated": simulated, "real_supplier_spend": not simulated},
            simulated=simulated,
            quality="reconciled",
            allow_unknown=True,
        )

    async def get_reservation(self, reservation_id: uuid.UUID) -> BudgetReservation:
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation = await uow.session.get(UsageReservation, reservation_id)
            if reservation is None:
                raise BudgetError("usage reservation does not exist")
            day = await uow.session.get(BudgetPeriod, reservation.day_budget_id)
            if day is None:
                raise BudgetError("usage reservation budget period is missing")
            result = _reservation(reservation, day.currency)
            await uow.commit()
            return result

    async def _settle(
        self,
        reservation_id: uuid.UUID,
        *,
        actual_amount: Decimal,
        provider: str,
        provider_request_id: str | None,
        pricing_snapshot: dict[str, object],
        usage: dict[str, object],
        simulated: bool,
        quality: str,
        allow_unknown: bool,
    ) -> UsageLedger:
        if not actual_amount.is_finite() or actual_amount < 0:
            raise ValueError("actual amount must be a finite non-negative Decimal")
        pricing = {
            **pricing_snapshot,
            "simulated": simulated,
            "billing_mode": "fake_simulated" if simulated else "supplier",
        }
        if quality not in {"estimated", "reported", "reconciled"}:
            raise ValueError("invalid usage ledger quality")
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation, day = await self._lock_reservation(uow.session, reservation_id)
            allowed = {"submitted"} | ({"unknown"} if allow_unknown else set())
            if reservation.state not in allowed:
                existing = await uow.session.scalar(
                    select(UsageLedger).where(
                        UsageLedger.reservation_id == reservation.id,
                        UsageLedger.entry_key.in_(
                            (
                                f"{reservation.request_key}:settle",
                                f"{reservation.request_key}:reconcile",
                            )
                        ),
                    )
                )
                if existing is not None:
                    if (
                        existing.native_amount != actual_amount
                        or existing.native_currency != self.limits.currency
                        or existing.provider != provider
                        or existing.provider_request_id != provider_request_id
                        or existing.pricing_snapshot != pricing
                        or existing.usage != usage
                        or existing.quality != quality
                    ):
                        raise BudgetError("conflicting receipt for a settled reservation")
                    await uow.commit()
                    return existing
                raise BudgetError(
                    f"reservation state {reservation.state} cannot be settled in this operation"
                )
            month = await uow.session.scalar(
                select(BudgetPeriod)
                .where(BudgetPeriod.id == reservation.month_budget_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if month is None:
                raise BudgetError("month budget period is missing")
            if day.currency != self.limits.currency:
                raise BudgetError("reservation currency no longer matches configured currency")
            day.reserved_amount -= reservation.estimated_amount
            month.reserved_amount -= reservation.estimated_amount
            if day.reserved_amount < 0 or month.reserved_amount < 0:
                raise BudgetError("reservation accounting would make reserved amount negative")
            day.spent_amount += actual_amount
            month.spent_amount += actual_amount
            reservation.state = "settled"
            entry_key = f"{reservation.request_key}:{'reconcile' if allow_unknown else 'settle'}"
            ledger = UsageLedger(
                reservation_id=reservation.id,
                entry_key=entry_key,
                provider_request_id=provider_request_id,
                provider=provider,
                native_amount=actual_amount,
                native_currency=self.limits.currency,
                budget_amount=actual_amount,
                budget_currency=self.limits.currency,
                fx_rate=Decimal("1"),
                pricing_snapshot=pricing,
                usage=usage,
                quality=quality,
            )
            uow.session.add(ledger)
            await uow.flush()
            await uow.commit()
            return ledger

    async def _lock_reservation(
        self,
        session: AsyncSession,
        reservation_id: uuid.UUID,
    ) -> tuple[UsageReservation, BudgetPeriod]:
        reservation = await session.scalar(
            select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
        )
        if reservation is None:
            raise BudgetError("usage reservation does not exist")
        day = await session.scalar(
            select(BudgetPeriod)
            .where(BudgetPeriod.id == reservation.day_budget_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if day is None:
            raise BudgetError("day budget period is missing")
        return reservation, day

    async def _ensure_periods(
        self,
        session: AsyncSession,
        *,
        at: datetime,
    ) -> tuple[BudgetPeriod, BudgetPeriod]:
        day_start, day_end = _day_bounds(at)
        month_start, month_end = _month_bounds(at)
        daily, monthly = self.limits.daily_limit, self.limits.monthly_limit
        if self.account_mode:
            # 与策略发布串行，跨账期和重启也只使用已发布的系统总额。
            await policies_lock(session)
            policy = (await read_policy(session)).policy
            daily = policy.daily_limit or Decimal(0)
            monthly = policy.monthly_limit or Decimal(0)
        rows = (
            ("day", day_start, day_end, daily),
            ("month", month_start, month_end, monthly),
        )
        for kind, start, end, limit in rows:
            statement = (
                insert(BudgetPeriod)
                .values(
                    id=uuid.uuid4(),
                    kind=kind,
                    period_start=start,
                    period_end=end,
                    currency=self.limits.currency,
                    limit_amount=limit,
                    reserved_amount=Decimal("0"),
                    spent_amount=Decimal("0"),
                )
                .on_conflict_do_nothing(index_elements=("kind", "period_start", "currency"))
            )
            await session.execute(statement)
        day = await session.scalar(
            select(BudgetPeriod).where(
                BudgetPeriod.kind == "day",
                BudgetPeriod.period_start == day_start,
                BudgetPeriod.currency == self.limits.currency,
            )
        )
        month = await session.scalar(
            select(BudgetPeriod).where(
                BudgetPeriod.kind == "month",
                BudgetPeriod.period_start == month_start,
                BudgetPeriod.currency == self.limits.currency,
            )
        )
        if day is None or month is None:
            raise BudgetError("unable to resolve current budget periods")
        changed = False
        if day.limit_amount != daily:
            day.limit_amount = daily
            changed = True
        if month.limit_amount != monthly:
            month.limit_amount = monthly
            changed = True
        if changed:
            await session.flush()
        return day, month


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        raise ValueError("budget time must include a timezone")
    return value.astimezone(UTC)


def _day_bounds(at: datetime) -> tuple[datetime, datetime]:
    local = at.astimezone(BUSINESS_TIMEZONE)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def _month_bounds(at: datetime) -> tuple[datetime, datetime]:
    local = at.astimezone(BUSINESS_TIMEZONE)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start.astimezone(UTC), end.astimezone(UTC)


def _snapshot(day: BudgetPeriod, month: BudgetPeriod) -> BudgetSnapshot:
    return BudgetSnapshot(
        currency=day.currency,
        day_limit=day.limit_amount,
        day_reserved=day.reserved_amount,
        day_spent=day.spent_amount,
        month_limit=month.limit_amount,
        month_reserved=month.reserved_amount,
        month_spent=month.spent_amount,
    )


def _reservation(reservation: UsageReservation, currency: str) -> BudgetReservation:
    return BudgetReservation(
        id=reservation.id,
        request_key=reservation.request_key,
        estimated_amount=reservation.estimated_amount,
        currency=currency,
        state=reservation.state,
    )


__all__ = [
    "BUSINESS_TIMEZONE",
    "BudgetError",
    "BudgetLimits",
    "BudgetReservation",
    "BudgetService",
    "BudgetSnapshot",
    "BudgetWaiting",
]
