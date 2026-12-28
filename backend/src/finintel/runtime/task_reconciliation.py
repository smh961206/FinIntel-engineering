"""任务中心待核分类。只读投影不参与费用结算、重试准入或任务调度。"""

from sqlalchemy import ColumnElement, and_, case, func, select

from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.live_health import reconciliation_clause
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
classifications = (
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


def pending_kind(kind: str) -> ColumnElement[bool]:
    return Task.id.in_(select(classifications.c.task_id).where(classifications.c.kind == kind))
