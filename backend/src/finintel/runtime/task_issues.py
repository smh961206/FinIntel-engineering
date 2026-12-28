"""按任务归并有依据的历史异常，不以尝试次数推断失败或重试原因。"""

import re
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.call_diagnostics import LABELS, code_for
from finintel.db.models import TaskAttempt
from finintel.runtime.models import TaskFailureGroup, TaskIssueHistory


def issue_code(value: object, reason: object) -> str | None:
    # 与巡检共用白名单细分通用失败码，原始错误内容不进入响应。
    if isinstance(value, str) and (diagnostic := code_for(reason)):
        return diagnostic
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,79}", value):
        return value
    return None


async def read_issue_histories(
    db: AsyncSession, ids: set[UUID], completed: set[UUID], *, detail: bool
) -> dict[UUID, TaskIssueHistory]:
    if not ids:
        return {}
    # 当前页只扫描有多次尝试的任务，详情不依赖尝试列表翻到哪一页。
    a = TaskAttempt
    rows = await db.execute(
        select(a.task_id, a.attempt_no, a.state, a.ended_at, a.error["code"], a.error["reason"])
        .where(a.task_id.in_(ids))
        .order_by(a.task_id, a.attempt_no)
    )
    groups: dict[UUID, dict[tuple[str, str | int], TaskFailureGroup]] = defaultdict(dict)
    succeeded: set[UUID] = set()
    for task_id, number, state, ended_at, raw_code, reason in rows:
        succeeded.discard(task_id)
        if state == "SUCCEEDED" and ended_at is not None and task_id in completed:
            succeeded.add(task_id)
        # 暂停、等授权及等预算也会中止尝试，不能将恢复执行算作失败后重试。
        if state not in ("FAILED", "LOST"):
            continue
        code = issue_code(raw_code, reason)
        key = (state, code or number)
        bucket = groups[task_id]
        if key in bucket:
            group = bucket[key]
            group.count += 1
            group.last_attempt = number
            group.last_at = ended_at
        else:
            bucket[key] = TaskFailureGroup(
                state=state,
                code=code,
                label=LABELS.get(code) if code else None,
                count=1,
                first_attempt=number,
                last_attempt=number,
                first_at=ended_at,
                last_at=ended_at,
            )
    return {
        task_id: TaskIssueHistory(
            failure_count=sum(g.count for g in bucket.values()),
            retry_succeeded=task_id in succeeded,
            groups=sorted(bucket.values(), key=lambda g: g.last_attempt, reverse=True)
            if detail
            else None,
        )
        for task_id, bucket in groups.items()
    }
