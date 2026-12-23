"""按场次和阶段汇总任务，历史失败和当前状态独立展示。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import Task, TaskAttempt, TranscriptSegment
from finintel.runtime.states import TASK_TERMINAL_STATES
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
FAILED_STATES = ("FAILED", "PARTIAL_SUCCESS")
SUCCESS_STATES = ("SUCCESS", "PARTIAL_SUCCESS")


class StageIssue(BaseModel):
    task_id: UUID
    state: str
    reason: str | None
    sequence: int | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    scope: str | None = None
    asr_retry_available: bool = False


class StageHealth(BaseModel):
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


def unrecovered_failure_clause() -> ColumnElement[bool]:
    """未恢复失败只包含尚未被同范围后续成功覆盖的 FAILED 任务。"""
    later = aliased(Task)
    stage = task_stage_expr(Task)
    recovered = (
        select(later.id)
        .where(
            later.content_id == Task.content_id,
            task_stage_expr(later) == stage,
            later.state.in_(SUCCESS_STATES),
            later.created_at > Task.created_at,
            or_(
                later.input_manifest["scope_key"].astext == Task.input_manifest["scope_key"].astext,
                stage.in_(("live.summary", "live.final_timeline")),
            ),
        )
        .correlate(Task)
        .exists()
    )
    return and_(Task.state == "FAILED", ~recovered)


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _scope_key(manifest: dict[str, Any]) -> str | None:
    value = manifest.get("scope_key")
    return value if isinstance(value, str) and value else None


def _offset(ms: int) -> str:
    hours, remainder = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = f".{ms % 1000:03d}" if ms % 1000 else ""
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{fraction}"


def _reason_code(value: str | None, state: str) -> str:
    return value if value and re.fullmatch("[A-Z][A-Z0-9_]{1,63}", value) else state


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
        segment_id = inputs.get("segment_id")
        try:
            key = UUID(segment_id) if isinstance(segment_id, str) else None
        except ValueError:
            key = None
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
        scope = f"逐字稿处理窗口 #{inputs['window']}"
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


def _recovered(
    stage: str,
    created_at: datetime,
    scope_key: str | None,
    successes: list[tuple[str, datetime, str | None]],
) -> bool:
    for success_stage, success_at, success_scope in successes:
        if success_stage != stage or success_at <= created_at:
            continue
        if stage in ("live.summary", "live.final_timeline") or (
            scope_key and success_scope == scope_key
        ):
            return True
    return False


async def stage_health(db: AsyncSession, content: UUID) -> list[StageHealth]:
    attempts = (
        select(TaskAttempt.task_id, func.count().label("n"))
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(Task.content_id == content)
        .group_by(TaskAttempt.task_id)
        .subquery()
    )
    q = (
        select(
            Task.kind,
            Task.state,
            Task.id,
            Task.updated_at,
            Task.created_at,
            Task.control_reason,
            Task.input_manifest,
            attempts.c.n,
        )
        .outerjoin(attempts, Task.id == attempts.c.task_id)
        .where(Task.content_id == content, Task.kind.in_(STAGE_SOURCE_KINDS))
        .order_by(Task.updated_at.desc(), Task.id.desc())
    )
    rows = list(await db.execute(q))
    segments = {
        key: (sequence, start, end)
        for key, sequence, start, end in await db.execute(
            select(
                TranscriptSegment.id,
                TranscriptSegment.sequence_no,
                TranscriptSegment.start_ms,
                TranscriptSegment.end_ms,
            ).where(TranscriptSegment.content_id == content)
        )
    }
    summarized = _summarize_stage_health(rows, segments)
    outer = (
        await db.execute(
            select(Task.id, Task.state, Task.updated_at, Task.result_manifest)
            .where(
                Task.content_id == content,
                Task.kind == "live.summary",
                Task.input_manifest["semantic_inputs"]["orchestrate"].astext
                == "whole-session-parallel-v1",
            )
            .order_by(Task.updated_at.desc(), Task.id.desc())
            .limit(1)
        )
    ).first()
    if outer and not any(row.kind == "live.final_timeline" for row in summarized):
        task_id, state, updated, result = outer
        workflow = ((result or {}).get("workflows") or {}).get("whole-session-parallel-v1") or {}
        steps = workflow.get("steps") or {}
        published = "timeline.publish" in steps
        if published:
            state, running, pending, failures = "SUCCESS", 0, 0, 0
        elif state == "RUNNING":
            running, pending, failures = 1, 0, 0
        elif state in TASK_TERMINAL_STATES:
            running, pending, failures = 0, 0, 1
        else:
            running, pending, failures = 0, 1, 0
        summarized.append(
            StageHealth(
                kind="live.final_timeline",
                stage=LABELS["live.final_timeline"],
                pending=pending,
                running=running,
                failures=failures,
                unrecovered_failures=failures,
                retries=0,
                last_at=updated,
                last_error="ANALYSIS_FAILED" if failures else None,
                last_task_id=task_id,
                state=state,
            )
        )
        summarized.sort(key=lambda row: STAGE_ORDER.index(row.kind))
    return summarized


def _summarize_stage_health(
    rows: Any, segments: dict[UUID, tuple[int, int, int]]
) -> list[StageHealth]:
    """按业务阶段聚合任务行；同场最终时间轴与整场总结分别统计。"""
    successes: list[tuple[str, datetime, str | None]] = []
    for kind, state, _key, _updated, created, _reason, manifest, _count in rows:
        stage = task_stage(kind, manifest)
        if state in SUCCESS_STATES and stage in LABELS:
            successes.append((stage, created, _scope_key(_mapping(manifest))))
    stats: dict[str, StageHealth] = {}
    pending_issues: dict[str, list[StageIssue]] = {}
    for kind, state, key, updated, created, reason, manifest, count in rows:
        stage = task_stage(kind, manifest)
        if stage not in LABELS:
            continue
        if stage not in stats:
            stats[stage] = StageHealth(
                kind=stage,
                stage=LABELS[stage],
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
        if state == "RUNNING":
            row.running += 1
        elif state == "RETRY_WAITING" and reason == UNKNOWN_SIDE_EFFECT_REASON:
            row.reconciling += 1
        elif state not in TASK_TERMINAL_STATES:
            row.pending += 1
        elif state in FAILED_STATES:
            if not row.failures:
                row.last_error = _reason_code(reason, state)
            row.failures += 1
            recovered = state != "FAILED" or _recovered(
                stage, created, _scope_key(_mapping(manifest)), successes
            )
            if not recovered:
                row.unrecovered_failures += 1
                pending_issues[stage].append(
                    issue_from_task(
                        kind=kind,
                        task_id=key,
                        state=state,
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
