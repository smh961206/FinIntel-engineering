"""直播调用与发布巡检。API 容器内只读运行，统计模型运行耗时，单独统计失败任务。"""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.call_diagnostics import code_for
from finintel.db.models import AgentRun, Creator, LiveSession, PlatformAccount, Task, TaskAttempt
from finintel.history import visible
from finintel.live_health import live_task_state
from finintel.runtime.exception_receipts import archive_marker
from finintel.runtime.task_filters import TaskFilters, scope_counts
from finintel.runtime.task_reconciliation import classifications
from finintel.task_stages import task_stage_expr


async def snapshot(db: AsyncSession, days: int) -> dict[str, Any]:
    if not 1 <= days <= 30:
        raise ValueError("巡检范围为 1 至 30 天")
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    await db.execute(text("SET LOCAL statement_timeout='12s'"))
    since = datetime.now(UTC) - timedelta(days=days)
    model = AgentRun.model_snapshot
    profile = func.coalesce(model["request_profile"].astext, AgentRun.agent_kind)
    version = func.concat_ws(
        "/",
        model["provider"].astext,
        model["model_id"].astext,
        model["config_version"].astext,
        model["policy_revision"].astext,
    )
    duration = func.extract("epoch", AgentRun.finished_at - AgentRun.created_at)
    runs = (
        select(
            Creator.name,
            PlatformAccount.platform,
            task_stage_expr(),
            profile,
            version,
            model["timeout_seconds"].astext,
            duration,
            AgentRun.state,
            TaskAttempt.error["reason"].astext,
            AgentRun.id,
            Task.id,
            LiveSession.id,
        )
        .select_from(AgentRun)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .join(LiveSession, LiveSession.content_id == Task.content_id)
        .join(Creator, Creator.id == LiveSession.creator_id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .where(
            AgentRun.created_at >= since,
            model["provider"].astext.is_not(None),
            model["provider"].astext != "fake",
            model["simulated"].astext.is_distinct_from("true"),
        )
        .order_by(AgentRun.created_at, AgentRun.id)
    )
    times: dict[tuple[str, ...], list[float]] = {}
    counts: Counter[tuple[str, ...]] = Counter()
    delays: Counter[tuple[str, ...]] = Counter()
    sessions = set()
    seen = set()
    for (
        creator,
        platform,
        stage,
        scene,
        rev,
        timeout,
        elapsed,
        state,
        reason,
        rid,
        _tid,
        sid,
    ) in await db.execute(runs):
        if rid in seen:
            continue
        seen.add(rid)
        sessions.add(sid)
        group = (creator, platform, stage, scene, rev, timeout)
        counts[group] += 1
        if elapsed is not None:
            times.setdefault(group, []).append(float(elapsed))
        if state not in ("VALIDATED", "SUCCESS") and code_for(reason) in {
            "CHAT_READ_TIMEOUT",
            "CHAT_WRITE_TIMEOUT",
            "CHAT_CONNECT_TIMEOUT",
            "CHAT_POOL_TIMEOUT",
            "AGENT_DEADLINE",
        }:
            delays[group] += 1
    latest = (
        select(version)
        .select_from(AgentRun)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(TaskAttempt.task_id == Task.id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
        .correlate(Task)
        .scalar_subquery()
    )
    failed = (
        select(
            Creator.name,
            PlatformAccount.platform,
            task_stage_expr(),
            latest,
            Task.result_manifest["failure"],
            live_task_state(),
            archive_marker(),
            classifications.c.kind,
            visible("live", LiveSession.id),
            Task.id,
        )
        .select_from(Task)
        .join(LiveSession, LiveSession.content_id == Task.content_id)
        .join(Creator, Creator.id == LiveSession.creator_id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(classifications, classifications.c.task_id == Task.id)
        .where(Task.state == "FAILED", visible("task", Task.id), Task.updated_at >= since)
    )
    errors: Counter[tuple[str, ...]] = Counter()
    failed_ids = set()
    for (
        creator,
        platform,
        stage,
        rev,
        failure,
        status,
        archived,
        kind,
        live,
        tid,
    ) in await db.execute(failed):
        if tid in failed_ids:
            continue
        failed_ids.add(tid)
        data = failure if isinstance(failure, dict) else {}
        code = code_for(data.get("reason")) or str(data.get("code") or "UNCLASSIFIED")
        errors[
            (creator, platform, stage, rev, code, "ARCHIVED" if archived else kind or status, live)
        ] += 1
    filters = TaskFilters(include_summary=True)
    _, _, summary = await scope_counts(db, filters.query(), filters)
    queues = await db.execute(
        select(
            Task.input_manifest["runtime_queue"].astext.label("queue_name"),
            Task.state,
            func.count(),
        )
        .where(Task.state.in_(("RUNNING", "QUEUED", "PENDING", "RETRY_WAITING")))
        .group_by("queue_name", Task.state)
    )
    pool = (
        (
            await db.execute(
                text("""SELECT current_setting('max_connections')::int AS capacity,
          count(*) AS clients,count(*) FILTER (WHERE wait_event_type='Lock') AS lock_waiters
          FROM pg_stat_activity WHERE backend_type='client backend'""")
            )
        )
        .mappings()
        .one()
    )
    return {
        "since": since.isoformat(),
        "sessions": len(sessions),
        "runs": len(seen),
        "latency_columns": [
            "博主",
            "平台",
            "阶段",
            "场景",
            "模型及配置",
            "时限秒",
            "运行数",
            "明确超时数",
            "有耗时数",
            "P95秒",
            "最大秒",
        ],
        "latency": [[*k, n, delays[k], *distribution(times.get(k, []))] for k, n in counts.items()],
        "failure_columns": [
            "博主",
            "平台",
            "阶段",
            "最近模型及配置",
            "原因",
            "当前分类",
            "场次可见",
            "窗口内更新的失败任务数",
        ],
        "failures": [[*k, n] for k, n in errors.items()],
        "all_tasks": summary.model_dump() if summary else None,
        "queues": [list(row) for row in queues],
        "postgres": dict(pool),
    }


def distribution(values: list[float]) -> tuple[int, float | None, float | None]:
    if not values:
        return 0, None, None
    ordered = sorted(values)
    return len(values), round(ordered[(95 * len(values) - 1) // 100], 3), round(ordered[-1], 3)


async def main() -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    database = _database(load_effective_settings(role=Role.API))
    try:
        async with database.session() as db, db.begin():
            report = await snapshot(db, args.days)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        await database.dispose()


if __name__ == "__main__":
    asyncio.run(main())
