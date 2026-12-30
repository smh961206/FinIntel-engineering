"""任务中心只读筛选。范围使用业务任务身份，汇总不依赖已加载页或尝试数。"""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    LiveSession,
    PlatformAccount,
    ProviderConfig,
    Task,
    TaskAttempt,
    UsageReservation,
)
from finintel.db.pagination import count_matches
from finintel.history import visible
from finintel.live_health import (
    RECONCILING,
    RECOVERED,
    live_task_state,
    reconciliation_clause,
    task_sequence_clause,
    unknown_hold_clause,
)
from finintel.runtime.errors import InvalidTaskInput
from finintel.runtime.exception_receipts import archive_marker
from finintel.runtime.ledger_usage import registered_bill_targets
from finintel.runtime.models import PromptUsage, TaskSort, TaskSummary
from finintel.runtime.states import TASK_TERMINAL_STATES, TaskState
from finintel.runtime.task_delivery import center_state, read_delivery, recovered_failure_clause
from finintel.runtime.task_reconciliation import TERMS, classifications, pending_kind
from finintel.runtime.task_replacements import replacements
from finintel.task_stages import (
    STAGE_LABELS,
    task_stage_clause,
    task_stage_expr,
    task_stages_clause,
)

PROGRESS_FILTERS = {
    "本场待登记": "PENDING",
    "本场排队": "QUEUED",
    "本场等前序": "WAITING_DEPENDENCY",
    "本场等重试": "RETRY_WAITING",
    "本场等授权": "WAITING_AUTH",
    "本场等预算": "WAITING_BUDGET",
    "本场已完成": "SUCCESS",
    "本场已取消": "CANCELLED",
    "本场待核对": "PARTIAL_SUCCESS",
    "本场运行": "RUNNING",
    "本场失败": "FAILED",
    "本场对账": "RECONCILING",
    "本场恢复": "RECOVERED",
    "本场替代": "REPLACED",
    "本场执行": "EXECUTIONS",
    "本场等待": "WAITING",
    "本场当前": "CURRENT",
    "本场其他等待": "OTHER",
    "本场历史失败": "HISTORY",
    "本场追加重试": "RETRIES",
}


def _progress_clause(term: str) -> ColumnElement[bool]:
    value = PROGRESS_FILTERS[term]
    if value in ("EXECUTIONS", "RETRIES"):
        return (
            select(TaskAttempt.id)
            .where(TaskAttempt.task_id == Task.id)
            .offset(int(value == "RETRIES"))
            .exists()
        )
    if value in ("WAITING", "OTHER"):
        pending = and_(
            Task.state.not_in((*TASK_TERMINAL_STATES, "RUNNING")),
            unknown_hold_clause().is_not(True),
        )
        return (
            pending
            if value == "WAITING"
            else and_(pending, Task.state.not_in(tuple(PROGRESS_FILTERS.values())))
        )
    if value in ("CANCELLED", "CURRENT", "REPLACED"):
        prior = Task.id.in_(select(replacements().c.prior))
        if value == "REPLACED":
            return prior
        if value == "CURRENT":
            return and_(~prior, live_task_state() != RECOVERED)
        return and_(Task.state == "CANCELLED", ~prior)
    if value == "HISTORY":
        return live_task_state().in_(("FAILED", RECOVERED))
    return live_task_state() == value


def live_metric_clause(term: str) -> ColumnElement[bool] | None:
    """只用于直播计数入口。普通失败筛选保留原始历史，不能反向套用直播统计。"""
    if term in PROGRESS_FILTERS:
        return and_(task_stage_expr().in_(STAGE_LABELS.keys()), _progress_clause(term))
    if term == "直播待对账":
        return live_task_state() == RECONCILING
    if term == "直播已恢复":
        return live_task_state() == RECOVERED
    if term == "直播历史异常":
        return live_task_state().in_(("FAILED", "PARTIAL_SUCCESS", RECOVERED))
    if term == "直播未恢复失败":
        return live_task_state().in_(("FAILED", "PARTIAL_SUCCESS"))
    if term == "直播积压":
        return and_(
            Task.state.not_in(sorted(TASK_TERMINAL_STATES)),
            Task.state != "RUNNING",
            unknown_hold_clause().is_not(True),
        )
    if term == "直播重试":
        # 计数是追加尝试次数，列表中每项任务仍只返回一次。
        return select(TaskAttempt.id).where(TaskAttempt.task_id == Task.id).offset(1).exists()
    return None


def _unrecovered() -> ColumnElement[bool]:
    return and_(Task.state == "FAILED", ~reconciliation_clause(), ~recovered_failure_clause())


def _states(states: list[TaskState]) -> ColumnElement[bool]:
    values = [item.value for item in states]
    if ("SUCCESS" in values) == ("PARTIAL_SUCCESS" in values):
        return Task.state.in_(values)
    return center_state().in_(values)


type TaskFocus = Literal["active", "waiting", "attention", "partial", "completed_today"]
type BillingState = Literal["reserved", "submitted", "unknown", "settled", "released"]
type TaskPlatform = Literal["douyin", "bilibili"]


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskFilters:
    state: TaskState | None = None
    states: list[TaskState] | None = None
    kind: str | None = None
    kinds: list[str] | None = None
    q: str | None = None
    live_session_id: UUID | None = None
    unrecovered: bool = False
    sequence: int | None = None
    created_from: datetime | None = None
    created_before: datetime | None = None
    platform: TaskPlatform | None = None
    account_id: UUID | None = None
    model_id: str | None = None
    prompt_version_id: UUID | None = None
    prompt_usage: PromptUsage | None = None
    glossary_version_id: UUID | None = None
    billing_state: BillingState | None = None
    sort: TaskSort | None = None
    focus: TaskFocus | None = None
    include_summary: bool = False

    def __post_init__(self) -> None:
        if self.prompt_usage and not self.prompt_version_id:
            raise InvalidTaskInput("按提示词用途筛选需要指定版本。")
        if self.sequence is not None and self.live_session_id is None:
            raise InvalidTaskInput("分片筛选需要指定直播场次。")
        for value in (self.created_from, self.created_before):
            if value is None:
                continue
            if value.utcoffset() is None:
                raise InvalidTaskInput("创建时间必须带时区。")
            try:
                value.astimezone(UTC)
            except OverflowError as exc:
                raise InvalidTaskInput("创建时间超出范围。") from exc
        if self.created_from and self.created_before and self.created_from >= self.created_before:
            raise InvalidTaskInput("创建时间上界须晚于下界。")
        if self.model_id is not None and (not self.model_id.strip() or "\0" in self.model_id):
            raise InvalidTaskInput("模型编号无效。")

    def query(self) -> Select[Task]:
        query = select(Task).where(visible("task", Task.id))
        if self.kind is not None:
            query = query.where(task_stage_clause(self.kind))
            if self.kind not in (
                "live.summary",
                "live.analysis",
                "live_segment.asr",
                "prompt.test",
            ) and not self.kind.startswith("prompt.test."):
                query = query.execution_options(raw_task_state_order=True)
        if self.kinds and (stages := task_stages_clause(self.kinds)) is not None:
            query = query.where(stages)
        if self.state is not None:
            query = query.where(_states([self.state]))
        if self.states:
            query = query.where(_states(self.states))
        if self.created_from:
            query = query.where(Task.created_at >= self.created_from.astimezone(UTC))
        if self.created_before:
            query = query.where(Task.created_at < self.created_before.astimezone(UTC))
        if self.live_session_id or self.platform or self.account_id:
            # 用同一场次验证来源、平台和账号。隐藏场次不能靠账号过滤再次暴露。
            live = select(LiveSession.id).where(
                LiveSession.content_id == Task.content_id, visible("live", LiveSession.id)
            )
            if self.live_session_id:
                live = live.where(LiveSession.id == self.live_session_id)
            if self.account_id:
                live = live.where(LiveSession.account_id == self.account_id)
            if self.platform:
                live = live.join(
                    PlatformAccount, PlatformAccount.id == LiveSession.account_id
                ).where(PlatformAccount.platform == self.platform)
            query = query.where(live.exists())
        if self.unrecovered:
            query = query.where(_unrecovered())
        if self.sequence is not None:
            query = query.where(task_sequence_clause(self.sequence))
        if self.glossary_version_id:
            inputs = Task.input_manifest["semantic_inputs"]
            query = query.where(
                Task.kind == "live_segment.correct",
                inputs["glossary_versions"].contains([str(self.glossary_version_id)]),
            )
        if self.prompt_usage:
            review = or_(Task.kind == "prompt.test", Task.kind.like("prompt.test.%"))
            query = query.where(review if self.prompt_usage == "review" else ~review)
        if self.model_id or self.billing_state or self.prompt_version_id:
            matched = self._run_match()
            if self.prompt_usage == "review" and not (self.model_id or self.billing_state):
                # 排队、回放或执行中途失败也属于评测。叠加调用条件时只认同一次运行。
                frozen = Task.input_manifest["semantic_inputs"]
                version = [str(self.prompt_version_id)]
                matched = or_(
                    frozen["baseline_ids"].contains(version),
                    frozen["candidate_ids"].contains(version),
                    matched,
                )
            query = query.where(matched)
        return query

    def _run_match(self) -> ColumnElement[bool]:
        from finintel.ai.service_policy import registered_provider_join

        # 先限定同一运行，再对任务做 EXISTS，防止跨尝试拼出匹配或多笔账单重复计数。
        if self.billing_state:
            runs = (
                registered_bill_targets()
                .where(UsageReservation.state == self.billing_state)
                .exists()
            )
        else:
            run = select(AgentRun.id).join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            if self.model_id or self.prompt_usage == "production":
                run = run.join(ProviderConfig, registered_provider_join())
            if self.prompt_usage == "production":
                run = run.where(
                    ProviderConfig.provider != "fake",
                    AgentRun.model_snapshot["simulated"].as_boolean().is_not(True),
                )
            runs = run.exists()
        runs = runs.where(TaskAttempt.task_id == Task.id)
        if self.model_id:
            runs = runs.where(ProviderConfig.model_id == self.model_id)
        if self.prompt_version_id:
            runs = runs.where(
                select(AgentPromptVersion.agent_run_id)
                .where(
                    AgentPromptVersion.agent_run_id == AgentRun.id,
                    AgentPromptVersion.prompt_version_id == self.prompt_version_id,
                )
                .exists()
            )
        return runs


def focus_clauses(now: datetime) -> dict[TaskFocus, ColumnElement[bool]]:
    zone = ZoneInfo("Asia/Shanghai")
    today = datetime.combine(now.astimezone(zone).date(), time.min, zone)
    return {
        "active": Task.state.not_in(sorted(TASK_TERMINAL_STATES)),
        "waiting": Task.state.in_(
            ("WAITING_DEPENDENCY", "WAITING_BUDGET", "WAITING_AUTH", "RETRY_WAITING")
        ),
        "attention": and_(
            ~pending_kind("DELIVERED"),
            ~pending_kind("CLOSED"),
            or_(
                and_(Task.state == "FAILED", ~recovered_failure_clause(), ~archive_marker()),
                reconciliation_clause(),
                Task.state.in_(("WAITING_BUDGET", "WAITING_AUTH")),
            ),
        ),
        "partial": center_state() == "PARTIAL_SUCCESS",
        "completed_today": and_(
            or_(Task.state == "SUCCESS", center_state() == "SUCCESS"),
            Task.updated_at >= today,
            Task.updated_at < today + timedelta(days=1),
        ),
    }


class TaskScope:
    """分页只截取行。范围、焦点和日期固定一次，在同一只读快照核验。"""

    def __init__(self, query: Select[Task], filters: TaskFilters) -> None:
        self.query = query
        self.filters = filters
        self.clauses = (
            focus_clauses(datetime.now(UTC)) if filters.include_summary or filters.focus else {}
        )
        self.focused = query.where(self.clauses[filters.focus]) if filters.focus else query

    async def counts(
        self, session: AsyncSession, page: list[Task]
    ) -> tuple[int, TaskSummary | None, set[UUID], set[UUID]]:
        if not self.filters.include_summary:
            total = await count_matches(session, self.focused)
            delivered, recovered = await read_delivery(session, page)
            return total, None, delivered, recovered

        replaced = Task.id.in_(select(replacements().c.prior))
        recovered_clause = recovered_failure_clause()
        # classifications 已按 reconciliation_clause 核对过费用和例外回执。
        reconciling = Task.id.in_(select(classifications.c.task_id))
        unresolved = and_(Task.state == "FAILED", ~reconciling, ~recovered_clause)
        metrics: dict[str, ColumnElement[bool]] = {
            "recovered": recovered_clause,
            "replaced": replaced,
            "cancelled": and_(Task.state == "CANCELLED", ~replaced),
            "unresolved": unresolved,
            "archived": and_(unresolved, archive_marker()),
            "reconciling": and_(reconciling, ~pending_kind("CLOSED")),
            "manually_closed": pending_kind("CLOSED"),
            **{f"{kind.lower()}_pending": pending_kind(kind) for kind in TERMS.values()},
        }
        metrics.update(self.clauses.items())
        counts = self.query.with_only_columns(
            func.count().label("total"),
            *(func.count().filter(clause).label(key) for key, clause in metrics.items()),
            maintain_column_froms=True,
        )
        # 复用统计语句中的交付和恢复 CTE。只带回当前页例外 ID，不限制后继证据范围。
        partial = [task.id for task in page if task.state == "PARTIAL_SUCCESS"]
        failed = [task.id for task in page if task.state == "FAILED"]
        if partial:
            counts = counts.add_columns(
                func.array_agg(Task.id)
                .filter(Task.id.in_(partial), center_state() == "SUCCESS")
                .label("page_delivered")
            )
        if failed:
            counts = counts.add_columns(
                func.array_agg(Task.id)
                .filter(Task.id.in_(failed), recovered_clause)
                .label("page_recovered")
            )
        row = (await session.execute(counts)).mappings().one()
        summary = TaskSummary.model_validate({key: row[key] for key in metrics})
        return (
            row[self.filters.focus or "total"],
            summary,
            set(row.get("page_delivered") or ()),
            set(row.get("page_recovered") or ()),
        )


async def scope_counts(
    session: AsyncSession, query: Select[Task], filters: TaskFilters
) -> tuple[Select[Task], int, TaskSummary | None]:
    """诊断只获取范围计数，无需读取列表。"""
    scope = TaskScope(query, filters)
    total, summary, _, _ = await scope.counts(session, [])
    return scope.focused, total, summary
