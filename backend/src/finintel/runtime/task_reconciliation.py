"""任务中心待核分类。只读投影不参与费用结算、重试准入或任务调度。"""

from sqlalchemy import ColumnElement, Text, and_, case, cast, func, select

from finintel.db.models import (
    AgentRun,
    LiveSession,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.live_health import reconciliation_clause
from finintel.live_policy import LIVE_REVIEW_KINDS
from finintel.runtime.ledger_usage import ledger_source, reservation_runs
from finintel.runtime.task_delivery import _pending, verified_exception

TERMS = {
    "费用待核": "BILLING",
    "已补交待核": "DELIVERED",
    "交付待核": "DELIVERY",
    "其他待核": "OTHER",
}

# 仅已按预留上限人工核账的未知响应可进入补交分支。没有流水不能推定费用已结。
_upper = (
    select(TaskAttempt.task_id)
    .select_from(reservation_runs())
    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
    .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
    .where(
        AgentRun.state == "UNKNOWN_EXTERNAL",
        TaskAttempt.state == "FAILED",
        TaskAttempt.attempt_no == 1,
        UsageReservation.state == "settled",
        ledger_source() == "manual_upper_bound",
    )
    .group_by(TaskAttempt.task_id)
    .having(func.count() == 1)
    .cte()
)
_manual = and_(
    Task.state == "FAILED",
    Task.id.in_(select(_upper.c.task_id)),
    # 多次尝试或无法定位到同一失败的估算账单需单独核实。
    ~select(TaskAttempt.id)
    .where(TaskAttempt.task_id == Task.id, TaskAttempt.attempt_no > 1)
    .correlate(Task)
    .exists(),
    Task.result_manifest["failure"]["side_effect_state"].astext == "unknown",
    Task.result_manifest["manual_reconciliation_required"].astext.is_distinct_from("true"),
    Task.control_reason.is_distinct_from("UNKNOWN_EXTERNAL_EFFECT"),
    Task.control_reason.is_distinct_from("ANALYSIS_PRIOR_USAGE"),
)
# 一次查询只分类一次，列表、详情、筛选、计数使用相同优先级。
_base = (
    select(
        Task.id.label("task_id"),
        case(
            (Task.id.in_(select(_pending.c.task_id)), "BILLING"),
            (and_(_manual, verified_exception(Task, "DELIVERED_PENDING")), "DELIVERED"),
            (_manual, "DELIVERY"),
            else_="OTHER",
        ).label("kind"),
    )
    .where(reconciliation_clause())
    .cte()
)


CLOSURE_KEY = "task.manual_closure."

# 限单次、单调用、单账单。沿直接和工具归属检查全部预留，额外预留或调整使旧确认失效。
_sole = (
    select(TaskAttempt.task_id, func.min(cast(UsageLedger.id, Text)).label("ledger"))
    .select_from(reservation_runs())
    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
    .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
    .where(TaskAttempt.task_id.in_(select(_base.c.task_id).where(_base.c.kind == "DELIVERY")))
    .group_by(TaskAttempt.task_id)
    .having(
        func.count() == 1,
        func.bool_and(
            and_(
                TaskAttempt.ended_at.is_not(None),
                AgentRun.finished_at.is_not(None),
                UsageLedger.budget_amount == UsageReservation.estimated_amount,
            )
        ),
    )
    .cte()
)
_single_run = (
    select(TaskAttempt.task_id)
    .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
    .where(TaskAttempt.task_id.in_(select(_sole.c.task_id)))
    .group_by(TaskAttempt.task_id)
    .having(func.count() == 1)
)
_marker = Setting.value
_cases = (
    select(
        Task.id.label("task_id"),
        _sole.c.ledger,
        func.coalesce(
            and_(
                _marker["closed"].as_boolean().is_(True),
                _marker["revision"].astext == cast(Task.revision, Text),
                _marker["ledger"].astext == _sole.c.ledger,
                _marker["token"].astext.is_not(None),
            ),
            False,
        ).label("closed"),
        func.concat(
            '"closure-',
            cast(Task.id, Text),
            "-",
            cast(Task.revision, Text),
            "-",
            _sole.c.ledger,
            "-",
            func.coalesce(_marker["token"].astext, "new"),
            '"',
        ).label("tag"),
    )
    .join(_sole, _sole.c.task_id == Task.id)
    .outerjoin(Setting, Setting.key == CLOSURE_KEY + cast(Task.id, Text))
    .where(
        Task.kind.in_(("live.summary", *LIVE_REVIEW_KINDS.values())),
        Task.id.in_(_single_run),
        Task.content_id.in_(
            select(LiveSession.content_id).where(LiveSession.state.in_(("CLOSED", "INTERRUPTED")))
        ),
    )
    .cte()
)
classifications = (
    select(
        _base.c.task_id,
        case((_cases.c.closed, "CLOSED"), else_=_base.c.kind).label("kind"),
        _cases.c.tag,
        _cases.c.ledger,
    )
    .outerjoin(_cases, _cases.c.task_id == _base.c.task_id)
    .cte()
)


def pending_kind(kind: str) -> ColumnElement[bool]:
    return Task.id.in_(select(classifications.c.task_id).where(classifications.c.kind == kind))
