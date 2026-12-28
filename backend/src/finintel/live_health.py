"""按场次和阶段汇总任务，历史失败和当前状态独立展示。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import BindParameter, Select, String, and_, bindparam, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import Task, TaskAttempt, TranscriptSegment
from finintel.history import visible
from finintel.runtime.states import TASK_TERMINAL_STATES
from finintel.runtime.task_delivery import (
    _clear,
    content_delivery,
    delivery_state,
    recovered_failure_clause,
    verified_exception,
)
from finintel.runtime.task_replacements import replacements
from finintel.task_stages import (
    STAGE_LABELS,
    STAGE_ORDER,
    STAGE_SOURCE_KINDS,
    task_stage,
    task_stage_expr,
)

UNKNOWN_SIDE_EFFECT_REASON = "unknown_external_side_effect"

WINDOW_SIZE = 6


def task_sequence_clause(sequence: int) -> ColumnElement[bool]:
    """本场任务是否属于该转写分片，或覆盖该分片的分段窗口。"""
    inputs = Task.input_manifest["semantic_inputs"]
    segment_ids = (
        select(cast(TranscriptSegment.id, String))
        .where(
            TranscriptSegment.content_id == Task.content_id,
            TranscriptSegment.sequence_no == sequence,
        )
        .correlate(Task)
    )
    return or_(
        and_(
            Task.kind == "live_segment.asr",
            inputs["sequence_no"].as_integer() == sequence,
        ),
        and_(
            Task.kind.in_(("live_segment.correct", "live_segment.classify_entities")),
            or_(
                inputs["segment_id"].astext.in_(segment_ids),
                inputs["correction"]["segment_id"].astext.in_(segment_ids),
                inputs["sample"]["segment_id"].astext.in_(segment_ids),
            ),
        ),
        and_(
            Task.kind == "transcript.reading_layout",
            inputs["window"].as_integer() == sequence // WINDOW_SIZE,
        ),
    )


LABELS = STAGE_LABELS
ISSUE_LIMIT = 8
# 仅用于只读聚合，不是 Task 状态。
RECOVERED = "RECOVERED"
RECONCILING = "RECONCILING"


class StageCounts(BaseModel):
    """在途、待对账、失败和重试沿用 StageHealth。未核实交付从旧失败数拆出。"""

    completed: int = 0
    cancelled: int = 0
    checking: int = 0
    executions: int = 0
    replaced: int = 0
    registering: int = 0
    queued: int = 0
    dependency: int = 0
    retrying: int = 0
    auth: int = 0
    budget: int = 0
    other: int = 0

    def register(self, state: str, attempts: int) -> None:
        self.executions += attempts
        match state:
            case "SUCCESS":
                self.completed += 1
            case "CANCELLED":
                self.cancelled += 1
            case "REPLACED":
                self.replaced += 1
            case "PARTIAL_SUCCESS":
                self.checking += 1
            case "PENDING":
                self.registering += 1
            case "QUEUED":
                self.queued += 1
            case "WAITING_DEPENDENCY":
                self.dependency += 1
            case "RETRY_WAITING":
                self.retrying += 1
            case "WAITING_AUTH":
                self.auth += 1
            case "WAITING_BUDGET":
                self.budget += 1
            case "RUNNING" | "FAILED" | "RECONCILING" | "RECOVERED":
                pass
            case _:
                self.other += 1


class StageIssue(BaseModel):
    verified_start: bool = False
    task_id: UUID
    state: str
    reason: str | None
    sequence: int | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    scope: str | None = None
    asr_retry_available: bool = False


class StageHealth(BaseModel):
    counts: StageCounts | None = None
    kind: str
    stage: str
    pending: int
    running: int
    failures: int
    unrecovered_failures: int = 0
    reconciling: int = 0
    retries: int
    last_at: AwareDatetime
    last_error: str | None
    last_task_id: UUID
    state: str
    issues: list[StageIssue] = Field(default_factory=list)


def unknown_hold_clause() -> ColumnElement[bool]:
    """费用未知、禁止自动重发的任务不再视为可调度积压。"""
    return and_(
        Task.state == "RETRY_WAITING",
        Task.control_reason == UNKNOWN_SIDE_EFFECT_REASON,
    )


def unfinished_text_task_clause() -> ColumnElement[bool]:
    """关场收尾只等待仍可能推进的文字任务，待对账缺口按已披露处理。"""
    return and_(Task.state.not_in(TASK_TERMINAL_STATES), ~unknown_hold_clause())


def blocks_text_closeout() -> ColumnElement[bool]:
    """API 和 Worker 共用。仅为总结预留、且无在途提交的暂停任务不阻塞关场。"""
    return and_(
        unfinished_text_task_clause(),
        ~and_(
            Task.state == "WAITING_BUDGET",
            Task.control_reason.is_not_distinct_from("creator_summary_reserve"),
            func.coalesce(Task.result_manifest["side_effect_state"].astext, "").not_in(
                ("submitted", "unknown")
            ),
        ),
    )


def reconciliation_clause() -> ColumnElement[bool]:
    return or_(
        unknown_hold_clause(),
        and_(
            Task.state.in_(("SUCCESS", "FAILED", "PARTIAL_SUCCESS")),
            or_(
                and_(~_clear(Task), ~verified_exception(Task, "LOCAL_FAILURE", "BACKFILLED")),
                func.coalesce(Task.control_reason, "").in_(
                    ("UNKNOWN_EXTERNAL_EFFECT", "ANALYSIS_PRIOR_USAGE")
                ),
            ),
        ),
    )


def live_task_state(
    contents: Sequence[UUID | BindParameter[UUID]] | None = None,
) -> ColumnElement[str]:
    """只读聚合与任务中心共用交付、补救和对账核验。内部标记不写回 Task。"""
    state, recovered = (
        content_delivery(contents)
        if contents is not None
        else (delivery_state(Task), recovered_failure_clause())
    )
    return case(
        (reconciliation_clause(), RECONCILING),
        (recovered, RECOVERED),
        else_=state,
    )


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _offset(ms: int) -> str:
    hours, remainder = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = f".{ms % 1000:03d}" if ms % 1000 else ""
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{fraction}"


def _reason_code(value: str | None, state: str) -> str:
    return value if value and re.fullmatch("[A-Z][A-Z0-9_]{1,63}", value) else state


def _correction_segment_id(manifest: object) -> UUID | None:
    inputs = _mapping(_mapping(manifest).get("semantic_inputs"))
    segment_id = (_mapping(inputs.get("correction")) or inputs).get("segment_id")
    try:
        return UUID(segment_id) if isinstance(segment_id, str) else None
    except ValueError:
        return None


def issue_from_task(
    *,
    kind: str,
    task_id: UUID,
    state: str,
    reason: str | None,
    manifest: dict[str, Any],
    segments: dict[UUID, tuple[int, int, int]],
) -> StageIssue:
    inputs = _mapping(manifest.get("semantic_inputs"))
    sequence = _number(inputs.get("sequence_no"))
    start = _number(inputs.get("start_ms"))
    end = _number(inputs.get("end_ms"))
    audio = _mapping(inputs.get("audio"))
    if start is None:
        start = _number(audio.get("start_ms"))
    samples = _number(audio.get("sample_count"))
    if start is not None and end is None and samples:
        end = start + (samples + 15) // 16
    if kind == "live_segment.correct":
        key = _correction_segment_id(manifest)
        if key and key in segments:
            sequence, start, end = segments[key]
    if kind == "transcript.reading_layout":
        window = _number(inputs.get("window"))
        if window is not None:
            sequence = window * WINDOW_SIZE
    scope = None
    if sequence is not None and start is not None and end is not None:
        scope = f"分片 #{sequence} · {_offset(start)}–{_offset(end)}"
    elif sequence is not None:
        scope = f"分片 #{sequence}"
    elif kind == "transcript.reading_layout" and _number(inputs.get("window")) is not None:
        scope = f"逐字稿分段批次 #{inputs['window']}"
    reason_code = _reason_code(reason, state) if reason or state else None
    return StageIssue(
        task_id=task_id,
        state=state,
        reason=reason_code,
        sequence=sequence,
        start_ms=start,
        end_ms=end,
        scope=scope,
        asr_retry_available=(
            kind == "live_segment.asr"
            and state == "FAILED"
            and reason_code
            in {
                "ASR_INPUT_INVALID",
                "ASR_SEQUENCE_CONFLICT",
                "ASR_MEDIA_INVALID",
                "ASR_NOT_AUTHORIZED",
            }
        ),
    )


async def stage_health(db: AsyncSession, content: UUID) -> list[StageHealth]:
    health, _ = await stage_overview(db, content)
    return health


def _stage_query() -> Select[*tuple[Any, ...]]:
    # 仅复用语句结构。场次内容每次绑定，任务、费用和历史交付仍从当前事务逐次核验。
    content: BindParameter[UUID] = bindparam("stage_content", type_=Task.content_id.type)
    attempts = (
        select(TaskAttempt.task_id, func.count().label("n"))
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(Task.content_id == content)
        .group_by(TaskAttempt.task_id)
        .subquery()
    )
    return (
        select(
            task_stage_expr(),
            live_task_state([content]),
            Task.id,
            Task.updated_at,
            Task.revision,
            Task.control_reason,
            # 阶段已由 SQL 归类。仅可能进入异常列表的任务需要读取输入以定位分片。
            case(
                (
                    Task.state.in_(("FAILED", "PARTIAL_SUCCESS")),
                    Task.input_manifest,
                )
            ),
            attempts.c.n,
        )
        .outerjoin(attempts, Task.id == attempts.c.task_id)
        .where(
            Task.content_id == content, Task.kind.in_(STAGE_SOURCE_KINDS), visible("task", Task.id)
        )
        .order_by(Task.updated_at.desc(), Task.id.desc())
    )


_STAGE_QUERY = _stage_query()


async def stage_overview(
    db: AsyncSession,
    content: UUID,
    *,
    summary_states: dict[UUID, tuple[int, str]] | None = None,
    detailed: bool = False,
    bundle_completed: bool = False,
) -> tuple[list[StageHealth], list[tuple[str, str, UUID]]]:
    """详情的阶段健康与任务分组复用同批已核实状态，避免两次扫描和状态漂移。"""
    rows = list(await db.execute(_STAGE_QUERY, {"stage_content": content}))
    if summary_states is not None:
        # 恢复过的失败也要保留，供进度按原创建顺序判断，不能使用已过滤的任务分组。
        summary_states.clear()
        summary_states.update(
            (key, (revision, state))
            for stage, state, key, _, revision, _, _, _ in rows
            if stage == "live.summary"
        )
    segment_ids = {
        segment
        for kind, state, _, _, _, _, manifest, _ in rows
        if kind == "live_segment.correct"
        and state in ("FAILED", "PARTIAL_SUCCESS", RECONCILING)
        and (segment := _correction_segment_id(manifest)) is not None
    }
    segments: dict[UUID, tuple[int, int, int]] = {}
    if segment_ids:
        positions = await db.execute(
            select(
                TranscriptSegment.id,
                TranscriptSegment.sequence_no,
                TranscriptSegment.start_ms,
                TranscriptSegment.end_ms,
            ).where(
                TranscriptSegment.content_id == content,
                TranscriptSegment.id.in_(segment_ids),
            )
        )
        segments = {key: (sequence, start, end) for key, sequence, start, end in positions}
    tasks = [
        (stage, state, key)
        for kind, state, key, _, _, _, manifest, _ in rows
        if (stage := task_stage(kind, manifest)) in LABELS and state != RECOVERED
    ]
    # 已结束长场本就要读整场覆盖。只有有效任务全部完成，才随同一次读取统计。
    if (
        bundle_completed
        and len(tasks) >= 3000
        and all(state in ("SUCCESS", "CANCELLED") for _, state, _ in tasks)
    ):
        detailed = True
    replaced: set[UUID] = set()
    if detailed:
        superseded = [
            key
            for _, state, key, _, _, reason, _, _ in rows
            if state == "CANCELLED" and reason == "input_superseded"
        ]
        if superseded:
            replaced.update(await db.scalars(select(replacements(superseded).c.prior)))
    health = _summarize_stage_health(rows, segments, replaced if detailed else None)
    if detailed:
        from finintel.processing_issues import verify_issues

        manifests = {r[2]: r[6] for r in rows if r[6]}
        # 只补查实际展示的待对账项，避免对整场成功记录重复执行费用对账子查询。
        missing = [
            i.task_id for group in health for i in group.issues if i.task_id not in manifests
        ]
        if missing:
            extra = await db.execute(
                select(Task.id, Task.input_manifest).where(
                    Task.content_id == content, Task.id.in_(missing)
                )
            )
            manifests.update({key: manifest for key, manifest in extra})
        await verify_issues(db, content, health, manifests)
    return health, tasks


def _summarize_stage_health(
    rows: Any, segments: dict[UUID, tuple[int, int, int]], replaced: set[UUID] | None = None
) -> list[StageHealth]:
    """按业务阶段聚合任务行；同场最终时间轴与整场总结分别统计。"""
    priority = {"CANCELLED": 0, "SUCCESS": 1, "FAILED": 2, "RETRY_WAITING": 4, "RUNNING": 5}
    stats: dict[str, StageHealth] = {}
    pending_issues: dict[str, list[StageIssue]] = {}
    for kind, state, key, updated, _revision, reason, manifest, count in rows:
        stage = task_stage(kind, manifest)
        if stage not in LABELS:
            continue
        original = state
        recovered = state == RECOVERED
        reconciling = state == RECONCILING or (
            state == "RETRY_WAITING" and reason == UNKNOWN_SIDE_EFFECT_REASON
        )
        if reconciling:
            original = RECONCILING
        if recovered:
            state = "SUCCESS"
        elif reconciling:
            state = "RETRY_WAITING"
        elif state == "PARTIAL_SUCCESS":
            # 能核实交付的记录已在 SQL 中投影为 SUCCESS。
            state = "FAILED"
        if stage not in stats:
            stats[stage] = StageHealth(
                kind=stage,
                stage=LABELS[stage],
                counts=StageCounts() if replaced is not None else None,
                pending=0,
                running=0,
                failures=0,
                unrecovered_failures=0,
                reconciling=0,
                retries=0,
                last_at=updated,
                last_error=None,
                last_task_id=key,
                state=state,
            )
            pending_issues[stage] = []
        row = stats[stage]
        if row.counts is not None:
            row.counts.register(
                "REPLACED" if replaced and key in replaced else original, count or 0
            )
        if priority.get(state, 3) > priority.get(row.state, 3):
            row.state = state
        if recovered:
            row.failures += 1
        elif state == "RUNNING":
            row.running += 1
        elif reconciling:
            row.reconciling += 1
        elif state not in TASK_TERMINAL_STATES:
            row.pending += 1
        elif state == "FAILED":
            if not row.unrecovered_failures:
                row.last_error = _reason_code(reason, state)
            row.failures += 1
            row.unrecovered_failures += 1
        if (state == "FAILED" and not recovered) or (reconciling and replaced is not None):
            pending_issues[stage].append(
                issue_from_task(
                    kind=kind,
                    task_id=key,
                    state=original,
                    reason=reason,
                    manifest=_mapping(manifest),
                    segments=segments,
                )
            )
        row.retries += max(0, (count or 0) - 1)
    for stage, issues in pending_issues.items():
        issues.sort(key=lambda item: (item.sequence is None, item.sequence or 0, str(item.task_id)))
        stats[stage].issues = issues[:ISSUE_LIMIT]
    return [stats[k] for k in STAGE_ORDER if k in stats]
