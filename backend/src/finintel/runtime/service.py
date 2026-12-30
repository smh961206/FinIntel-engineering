"""Business-authoritative Task/Attempt runtime.

Procrastinate wakes this service but never owns Task state.  Every state
transition is a short PostgreSQL transaction and successful promotion checks
the latest immutable dispatch generation and monotonic fence.
"""

from __future__ import annotations

import hashlib
import json
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked
from finintel.db.invariants import barrier_can_release, task_and_outbox
from finintel.db.local_retry import local_transaction
from finintel.db.models import (
    AgentRun,
    AuditLog,
    DomainEvent,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    Outbox,
    PlatformCredential,
    Task,
    TaskAttempt,
    TaskDependency,
    UsageLedger,
    UsageReservation,
    WorkflowBarrier,
    WorkflowRun,
)
from finintel.db.notifications import notify_summary_transition
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.history import task_delete_blocker, visible
from finintel.live_health import reconciliation_clause
from finintel.live_policy import LIVE_TASK_KINDS
from finintel.recording.retirement import lock_processable_session
from finintel.runtime.config import RuntimeConfig, RuntimeLimits
from finintel.runtime.errors import (
    AttemptNotFound,
    IdempotencyConflict,
    InvalidAttemptTransition,
    InvalidTaskInput,
    InvalidTaskTransition,
    LeaseExpired,
    MissingRuntimeConfiguration,
    RerunNotAllowed,
    StaleDispatchGeneration,
    StaleFence,
    TaskControlRevoked,
    TaskNotFound,
)
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.exception_receipts import archive_marker
from finintel.runtime.ledger_usage import reservation_runs
from finintel.runtime.models import EventTopic, TaskContext, TaskDTO, TaskPayload, TaskSummary
from finintel.runtime.states import (
    TASK_TERMINAL_STATES,
    AttemptState,
    JoinPolicy,
    TaskControl,
    TaskState,
    ensure_attempt_transition,
    ensure_task_transition,
    is_terminal_task_state,
)
from finintel.runtime.task_context import context_search, read_task_contexts, task_display_reason
from finintel.runtime.task_delivery import (
    center_state,
    read_detail_delivery,
    recovered_failure_clause,
)
from finintel.runtime.task_filters import (
    TaskFilters,
    TaskScope,
    _unrecovered,
    live_metric_clause,
)
from finintel.runtime.task_paging import latest_attempt_times, task_page
from finintel.runtime.task_reconciliation import TERMS, pending_kind
from finintel.runtime.task_replacements import replacements
from finintel.runtime_settings import runtime_value
from finintel.search import contains, label_selected, search_terms
from finintel.task_stages import (
    task_stage,
    task_stage_clause,
)
from finintel.transcription.capacity import asr_capacity

type ResultPublisher = Callable[[AsyncSession, Task], Awaitable[dict[str, object]]]

ACTIVE_TASK_STATES = frozenset(TaskState) - TASK_TERMINAL_STATES
SAFE_SIDE_EFFECT_STATES = frozenset({"none", "not_sent", "confirmed"})
UNKNOWN_SIDE_EFFECT_REASON = "unknown_external_side_effect"

TASK_KIND_LABELS = {
    "runtime.fake": "运行时模拟任务",
    "ai.fake": "AI 模拟任务",
    "prompt.test": "提示词样本回放",
    "prompt.test.correction": "逐字稿校对 A/B 评测",
    "prompt.test.topics": "实时主题时间轴 A/B 评测",
    "prompt.test.summary": "下播整场总结 A/B 评测",
    "prompt.test.reading": "语义分段 A/B 评测",
    "prompt.test.partial_report": "阶段报告 A/B 评测",
    "live_segment.asr": "直播转写",
    "live_segment.correct": "逐字稿校对",
    "live_segment.classify_entities": "财经实体识别",
    "transcript.reading_layout": "语义分段",
    "live.analysis": "主题与整场总结",
    "live.topics": "实时主题时间轴",
    "live.summary": "下播整场总结",
    "timeline.delta": "主题时间轴更新",
    "live.partial_report": "阶段报告",
    "live.partial_report.index": "报告索引",
}

TASK_KIND_SEARCH_ALIASES = {
    "live_segment.asr": ("转写", "直播音频转写"),
    "live_segment.correct": ("校对", "直播逐字稿校对"),
    "transcript.reading_layout": ("分段", "逐字稿语义分段"),
    "live.analysis": ("主题与总结", "直播主题与整场总结"),
    "live.topics": ("增量时间轴", "时间轴"),
    "live.summary": ("总结", "整场总结"),
    "timeline.delta": ("时间轴更新", "直播主题时间轴更新"),
    "live.partial_report": ("直播阶段报告生成",),
    "live.partial_report.index": ("直播报告索引",),
    "prompt.test.correction": ("提示词校对 A/B 评测",),
    "prompt.test.reading": ("提示词排版 A/B 评测",),
    "prompt.test.topics": ("增量时间轴 A/B 评测",),
    "prompt.test.summary": ("整场总结 A/B 评测",),
    "prompt.test.partial_report": ("阶段报告 A/B 评测",),
}

TASK_STATE_LABELS = {
    "PENDING": "等待登记",
    "QUEUED": "排队中",
    "RUNNING": "运行中",
    "WAITING_DEPENDENCY": "等待依赖",
    "WAITING_BUDGET": "等待预算",
    "WAITING_AUTH": "等待授权",
    "RETRY_WAITING": "重试等待",
    "PARTIAL_SUCCESS": "待核验",
    "FAILED": "失败",
    "CANCELLED": "已取消",
    "SUCCESS": "成功",
}

# 完整交付状态词只查投影，不能被内容标题、旧错误码或相邻状态的子串扩大。
# 旧文案只做精确兼容，避免“完成”同时命中待核验任务。
_DELIVERY_TERMS = {
    "待核验": "PARTIAL_SUCCESS",
    "结果待核验": "PARTIAL_SUCCESS",
    "任务结果待核验": "PARTIAL_SUCCESS",
    "部分完成": "PARTIAL_SUCCESS",
    "PARTIAL_SUCCESS": "PARTIAL_SUCCESS",
    "已完成": "SUCCESS",
    "完成": "SUCCESS",
    "成功": "SUCCESS",
    "SUCCESS": "SUCCESS",
}

_HISTORY_TERMS = (
    *TERMS,
    "已人工结案",
    "待核总数",
    "已归档",
    "已替代",
    "已取消",
    "待对账",
    "未恢复失败",
)
_RECOVERED_TERMS = ("已恢复", "历史失败，已恢复", "历史失败已恢复")

TASK_CONTROL_LABELS = {
    "pause_requested": "暂停中",
    "paused": "已暂停",
    "cancel_requested": "取消中",
}


def task_search_filter(
    query: str | None, *, live_scope: bool = False
) -> ColumnElement[bool] | None:
    """按编号、类型、状态、平台及页面显示文案搜索全量任务。"""
    terms = search_terms(query)
    if not terms:
        return None
    clauses: list[ColumnElement[bool]] = []
    # 只有指定场次的首词可作为直播计数条件，其余关键词仍在该范围内求交集。
    if live_scope and (metric := live_metric_clause(terms[0])) is not None:
        clauses.append(metric)
        terms = terms[1:]
    for term in terms:
        # 状态同名的博主或标题可加引号。非保留词仍按原来的字面搜索处理。
        if (term.startswith("“") and term.endswith("”")) or (
            term.startswith('"') and term.endswith('"')
        ):
            name = term[1:-1]
            if (
                name.upper() in _DELIVERY_TERMS
                or name in _HISTORY_TERMS
                or name in _RECOVERED_TERMS
                or name == "输入缺失"
            ):
                clauses.append(context_search(name))
                continue
        if state_term := _DELIVERY_TERMS.get(term.upper()):
            clauses.append(center_state() == state_term)
            continue
        if term in TERMS:
            clauses.append(pending_kind(TERMS[term]))
            continue
        if term == "已人工结案":
            clauses.append(pending_kind("CLOSED"))
            continue
        if term in ("待核总数", "待对账"):
            clauses.append(and_(reconciliation_clause(), ~pending_kind("CLOSED")))
            continue
        if term == "已归档":
            clauses.append(and_(_unrecovered(), archive_marker()))
            continue
        if term in ("已替代", "已取消"):
            replaced = Task.id.in_(select(replacements().c.prior))
            clauses.append(
                and_(Task.state == "CANCELLED", replaced if term == "已替代" else ~replaced)
            )
            continue
        if term == "未恢复失败":
            clauses.append(_unrecovered())
            continue
        if term in _RECOVERED_TERMS:
            clauses.append(recovered_failure_clause())
            continue
        if term == "输入缺失":
            clauses.append(
                and_(
                    Task.kind == "runtime.fake",
                    Task.input_manifest["fake_mode"].astext == "partial_success",
                )
            )
            continue
        options: list[ColumnElement[bool]] = [
            contains(Task.id, term),
            contains(Task.kind, term),
            contains(Task.control, term),
            contains(Task.control_reason, term),
            contains(Task.content_id, term),
            context_search(term),
            contains(Task.updated_at, term),
            contains(Task.available_at, term),
            contains(
                func.to_char(
                    func.timezone("Asia/Shanghai", Task.available_at), "YYYY/MM/DD HH24:MI:SS"
                ),
                term,
            ),
            contains(
                func.to_char(
                    func.timezone("Asia/Shanghai", Task.updated_at), "YYYY/MM/DD HH24:MI:SS"
                ),
                term,
            ),
        ]
        for kind, label in TASK_KIND_LABELS.items():
            aliases = TASK_KIND_SEARCH_ALIASES.get(kind, ())
            if label_selected(term, kind, label, *aliases):
                options.append(task_stage_clause(kind))
        for state, label in TASK_STATE_LABELS.items():
            aliases = ("已完成",) if state == "SUCCESS" else ()
            if label_selected(term, state, label, *aliases):
                options.append(
                    (center_state() if state in ("SUCCESS", "PARTIAL_SUCCESS") else Task.state)
                    == state
                )
        if label_selected(term, "已恢复"):
            options.append(recovered_failure_clause())
        for control, label in TASK_CONTROL_LABELS.items():
            if label_selected(term, label):
                options.append(Task.control == control)
        if label_selected(term, "bilibili", "B站"):
            options.append(contains(Task.kind, "bilibili"))
        if label_selected(term, "douyin", "抖音"):
            options.append(contains(Task.kind, "douyin"))
        clauses.append(or_(*options))
    return and_(*clauses)


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskDraft:
    """Canonical input used to derive a task idempotency key."""

    task_id: uuid.UUID | None = None
    kind: str
    queue: str
    workflow_key: str
    workflow_version: str
    scope_key: str
    node_id: str
    semantic_inputs: dict[str, object]
    config_signature: str
    input_manifest: dict[str, object] = field(default_factory=dict)
    priority: int = 0
    content_id: uuid.UUID | None = None
    workflow_run_id: uuid.UUID | None = None
    rerun_generation: int = 0
    external_side_effects: bool = False
    handler: str = "fake"
    hold_artifact_id: uuid.UUID | None = None

    def idempotency_key(self) -> str:
        canonical = {
            "config_signature": self.config_signature,
            "kind": self.kind,
            "node_id": self.node_id,
            "rerun_generation": self.rerun_generation,
            "scope_key": self.scope_key,
            "semantic_inputs": self.semantic_inputs,
            "workflow_key": self.workflow_key,
            "workflow_version": self.workflow_version,
        }
        if self.hold_artifact_id is not None:
            canonical["hold_artifact_id"] = str(self.hold_artifact_id)
        encoded = json.dumps(
            canonical,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        return f"task-v1:{hashlib.sha256(encoded).hexdigest()}"

    def manifest(self) -> dict[str, object]:
        manifest = dict(self.input_manifest)
        manifest.update(
            {
                "schema_version": "1",
                "runtime_queue": self.queue,
                "runtime_handler": self.handler,
                "external_side_effects": self.external_side_effects,
                "workflow_key": self.workflow_key,
                "workflow_version": self.workflow_version,
                "scope_key": self.scope_key,
                "node_id": self.node_id,
                "semantic_inputs": self.semantic_inputs,
                "config_signature": self.config_signature,
            }
        )
        return manifest


@dataclass(frozen=True, slots=True)
class ClaimedAttempt:
    task_id: uuid.UUID
    attempt_id: uuid.UUID
    attempt_no: int
    fence: int
    dispatch_generation: int
    worker_id: str
    input_manifest: dict[str, object]
    priority: int
    queue: str


@dataclass(frozen=True, slots=True)
class ClaimRejected:
    reason: str


@dataclass(frozen=True, slots=True)
class HeartbeatResult:
    valid: bool
    control: TaskControl
    reason: str


@dataclass(frozen=True, slots=True)
class DependencyDecision:
    ready: bool
    should_fail: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class TaskView:
    task: Task
    attempt_no: int
    delete_blocker: str | None = None
    context: TaskContext | None = None
    duration_ms: int | None = None
    delivered: bool = False

    def dto(self) -> TaskDTO:
        manifest = dict(self.task.result_manifest)
        version_ids: list[uuid.UUID] = []
        raw_version_ids = manifest.get("result_version_ids", [])
        if isinstance(raw_version_ids, list):
            for value in raw_version_ids:
                if isinstance(value, str):
                    try:
                        version_ids.append(uuid.UUID(value))
                    except ValueError:
                        continue
        raw_missing = manifest.get("missing_inputs", [])
        missing_inputs = (
            [str(value) for value in raw_missing] if isinstance(raw_missing, list) else []
        )
        result_url = manifest.get("result_resource_url")
        return TaskDTO(
            id=self.task.id,
            kind=self.task.kind,
            stage=task_stage(self.task.kind, self.task.input_manifest),
            content_id=self.task.content_id,
            context=self.context,
            state=TaskState.SUCCESS
            if self.delivered and self.task.state == "PARTIAL_SUCCESS"
            else TaskState(self.task.state),
            control=TaskControl(self.task.control),
            reason=task_display_reason(self.task),
            progress=(None if self.task.progress is None else float(self.task.progress)),
            attempt_no=self.attempt_no,
            duration_ms=self.duration_ms,
            available_at=self.task.available_at,
            updated_at=self.task.updated_at,
            revision=self.task.revision,
            result_version_ids=version_ids,
            result_resource_url=result_url if isinstance(result_url, str) else None,
            missing_inputs=missing_inputs,
            cancel_allowed=(
                not is_terminal_task_state(self.task.state)
                and self.task.control != TaskControl.CANCEL_REQUESTED
            ),
        )


async def analysis_attempt_limit(db: AsyncSession, defaults: int) -> int:
    retries = await runtime_value(db, "ai_retries", defaults - 1)
    return min(defaults, retries + 1)


class TaskRuntime:
    """Task/Attempt command service."""

    def __init__(
        self,
        database: Database,
        *,
        limits: RuntimeLimits,
        config: RuntimeConfig | None = None,
        event_writer: DomainEventWriter | None = None,
    ) -> None:
        self.database = database
        self.limits = limits
        self.config = config
        self.events = event_writer or DomainEventWriter()

    @staticmethod
    def _unknown_effect(task: Task) -> bool:
        manifest = task.result_manifest
        return task.control_reason == UNKNOWN_SIDE_EFFECT_REASON or any(
            isinstance(info, dict) and info.get("side_effect_state") in ("submitted", "unknown")
            for info in (manifest, manifest.get("failure"), manifest.get("recovery"))
        )

    @staticmethod
    def retry_approval_required(task: Task) -> bool:
        """费用对账后仍需显式批准一次重发；批准与具体任务尝试/账本绑定。"""
        if not TaskRuntime._unknown_effect(task):
            return False
        key = "asr_resend_ledger_id" if task.kind == "live_segment.asr" else "resend_ledger_id"
        return not task.result_manifest.get(key)

    @staticmethod
    def asr_resend_required(task: Task) -> bool:
        return task.kind == "live_segment.asr" and TaskRuntime.retry_approval_required(task)

    @staticmethod
    async def reconciliation_required(session: AsyncSession, task: Task) -> bool:
        """取消可能改写控制原因，仍需按任务检查所有尝试的付费预留。"""
        usage = (
            select(UsageReservation.id)
            .select_from(reservation_runs())
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(TaskAttempt.task_id == task.id)
        )
        pending = usage.where(UsageReservation.state.in_(("reserved", "submitted", "unknown")))
        if await session.scalar(select(pending.exists())):
            return True
        if not TaskRuntime._unknown_effect(task):
            return False
        latest = (
            select(TaskAttempt.id)
            .where(TaskAttempt.task_id == task.id)
            .order_by(TaskAttempt.attempt_no.desc())
            .limit(1)
            .correlate(None)
            .scalar_subquery()
        )
        proof = usage.join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id).where(
            TaskAttempt.id == latest, UsageLedger.quality == "reconciled"
        )
        approved = task.result_manifest.get("asr_resend_ledger_id")
        if task.kind == "live_segment.asr" and approved:
            try:
                proof = proof.where(UsageLedger.id == uuid.UUID(str(approved)))
            except ValueError:
                return True
        return not await session.scalar(select(proof.exists()))

    async def create_task(
        self,
        draft: TaskDraft,
        *,
        dependency_ids: tuple[uuid.UUID, ...] = (),
        join_policy: JoinPolicy = JoinPolicy.SUCCESS,
        guard: Callable[[AsyncSession], Awaitable[None]] | None = None,
    ) -> TaskView:
        idempotency_key = draft.idempotency_key()
        existing = await self._get_task_by_idempotency_key(idempotency_key)
        if existing is not None:
            return await self.get_task(existing.id)
        if draft.kind == "live_segment.asr":
            if self.config is None:
                raise MissingRuntimeConfiguration("缺少 ASR 并发配置")
            if draft.content_id is None:
                raise ValueError("ASR 任务缺少直播内容归属")
        if self.config is not None and draft.queue not in self.config.queues.queues:
            raise MissingRuntimeConfiguration(f"unknown runtime queue: {draft.queue}")
        try:
            return await self._create_task_transaction(
                draft,
                dependency_ids=dependency_ids,
                join_policy=join_policy,
                guard=guard,
            )
        except IntegrityError:
            existing = await self._get_task_by_idempotency_key(idempotency_key)
            if existing is None:
                raise
            return await self.get_task(existing.id)

    async def _create_task_transaction(
        self,
        draft: TaskDraft,
        *,
        dependency_ids: tuple[uuid.UUID, ...],
        join_policy: JoinPolicy,
        rerun_of_task_id: uuid.UUID | None = None,
        guard: Callable[[AsyncSession], Awaitable[None]] | None = None,
    ) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            # 与历史删除统一先锁场次，再由各任务锁源任务或媒体，直到任务和 Outbox 提交。
            if (
                draft.kind in LIVE_TASK_KINDS
                and draft.content_id is not None
                and not await lock_processable_session(uow.session, draft.content_id)
            ):
                if rerun_of_task_id is not None:
                    raise RerunNotAllowed("本场录制已删除，无法重跑。")
                raise InvalidTaskInput("本场录制已删除，无法创建新任务。")
            if guard:
                await guard(uow.session)
            from finintel.ai.service_policy import freeze_task_route
            from finintel.quality_batch import guard_dispatch

            await guard_dispatch(uow.session, draft)
            manifest = draft.manifest()
            await freeze_task_route(uow.session, manifest)
            # 从可信配置冻结新建直播分析任务的尝试上限，不能由传入的清单或重跑继承。
            manifest.pop("analysis_max_attempts", None)
            if draft.handler == "live.analysis" and "quality_batch" not in manifest:
                manifest["analysis_max_attempts"] = await analysis_attempt_limit(
                    uow.session, self.limits.retry_max_attempts
                )
            task = Task(
                id=draft.task_id or uuid.uuid4(),
                kind=draft.kind,
                content_id=draft.content_id,
                state=(
                    TaskState.WAITING_DEPENDENCY.value if dependency_ids else TaskState.QUEUED.value
                ),
                idempotency_key=draft.idempotency_key(),
                input_manifest=manifest,
                priority=draft.priority,
                dispatch_generation=0 if dependency_ids else 1,
                workflow_key=draft.workflow_key,
                workflow_version=draft.workflow_version,
                workflow_run_id=draft.workflow_run_id,
                rerun_of_task_id=rerun_of_task_id,
            )
            if dependency_ids:
                uow.session.add(task)
                await uow.session.flush()
                dependency_set = set(dependency_ids)
                for dependency_id in dependency_set:
                    if dependency_id == task.id:
                        raise InvalidTaskInput("a task cannot depend on itself")
                    dependency_exists = await uow.session.scalar(
                        select(Task.id).where(Task.id == dependency_id)
                    )
                    if dependency_exists is None:
                        raise InvalidTaskInput(f"dependency does not exist: {dependency_id}")
                    uow.session.add(
                        TaskDependency(
                            task_id=task.id,
                            depends_on_id=dependency_id,
                            join_policy=join_policy.value,
                        )
                    )
            else:
                await task_and_outbox(
                    uow.session,
                    task=task,
                    topic="task.dispatch",
                    outbox_payload=self._dispatch_payload(task),
                )
            await uow.flush()
            if draft.hold_artifact_id is not None:
                artifact = await uow.session.scalar(
                    select(MediaArtifact)
                    .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
                    .where(
                        MediaArtifact.id == draft.hold_artifact_id,
                        MediaArtifact.content_id == task.content_id,
                        MediaArtifact.released_at.is_(None),
                        MediaBlob.state == "ready",
                        MediaBlob.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if artifact is None:
                    raise InvalidTaskInput("媒体已释放、不可用或与任务内容不匹配")
                uow.session.add(MediaHold(artifact_id=artifact.id, task_id=task.id, reason="asr"))
                await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=0,
                reason="task_created",
            )
            await uow.commit()
            return TaskView(task=task, attempt_no=0)

    async def get_task(self, task_id: uuid.UUID, *, visible_only: bool = False) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            if visible_only:
                await page_snapshot(uow.session)
            task = (
                await uow.session.scalar(
                    select(Task).where(Task.id == task_id, visible("task", Task.id))
                )
                if visible_only
                else await uow.session.get(Task, task_id)
            )
            if task is None:
                raise TaskNotFound(f"task does not exist: {task_id}")
            attempt_no = await self._latest_attempt_no(uow.session, task_id)
            blocker = await task_delete_blocker(uow.session, task) if visible_only else None
            delivered: set[uuid.UUID] = set()
            contexts = {}
            if visible_only:
                delivered, recovered, target = await read_detail_delivery(uow.session, task)
                contexts = await read_task_contexts(
                    uow.session,
                    [task],
                    detail=True,
                    delivered=delivered,
                    recovered=recovered,
                    recovery_targets={task.id: target} if target else {},
                )
            await uow.commit()
            return TaskView(
                task=task,
                attempt_no=attempt_no,
                delete_blocker=blocker,
                context=contexts.get(task.id),
                delivered=task.id in delivered,
            )

    async def list_tasks(
        self,
        *,
        state: TaskState | None = None,
        states: list[TaskState] | None = None,
        kind: str | None = None,
        kinds: list[str] | None = None,
        q: str | None = None,
        live_session_id: uuid.UUID | None = None,
        unrecovered: bool = False,
        sequence: int | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[TaskView], str | None, int]:
        rows, next_cursor, total, _ = await self.query_tasks(
            TaskFilters(
                state=state,
                states=states,
                kind=kind,
                kinds=kinds,
                q=q,
                live_session_id=live_session_id,
                unrecovered=unrecovered,
                sequence=sequence,
            ),
            limit=limit,
            cursor=cursor,
        )
        return rows, next_cursor, total

    async def query_tasks(
        self,
        filters: TaskFilters,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[TaskView], str | None, int, TaskSummary | None]:
        if not 1 <= limit <= 100:
            raise ValueError("task limit must be between 1 and 100")
        async with UnitOfWork(self.database.session_factory) as uow:
            await page_snapshot(uow.session)
            # 统计和历史交付包含多层子计划。仅本次只读事务避免编译，不改变连接池默认配置。
            await uow.session.execute(text("SET LOCAL jit = off"))
            query = filters.query()
            if (
                search := task_search_filter(
                    filters.q, live_scope=filters.live_session_id is not None
                )
            ) is not None:
                query = query.where(search)
            scope = TaskScope(query, filters)
            rows, next_cursor = await task_page(
                uow.session, scope.focused, filters.sort or "created", cursor, limit
            )
            attempts = await latest_attempt_times(uow.session, [row.id for row in rows])
            total, summary, delivered, recovered = await scope.counts(uow.session, rows)
            contexts = await read_task_contexts(
                uow.session,
                rows,
                delivered=delivered,
                recovered=recovered,
                repeated={key for key, (number, _) in attempts.items() if number > 1},
            )
            await uow.commit()
            return (
                [
                    TaskView(
                        task=row,
                        attempt_no=attempts[row.id][0] if row.id in attempts else 0,
                        duration_ms=attempts[row.id][1] if row.id in attempts else None,
                        context=contexts.get(row.id),
                        delivered=row.id in delivered,
                    )
                    for row in rows
                ],
                next_cursor,
                total,
                summary,
            )

    async def list_attempts(
        self,
        task_id: uuid.UUID,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[TaskAttempt], str | None, int]:
        if not 1 <= limit <= 100:
            raise ValueError("attempt limit must be between 1 and 100")
        after = int(cursor) if cursor is not None else None
        async with UnitOfWork(self.database.session_factory) as uow:
            await page_snapshot(uow.session)
            if (
                await uow.session.scalar(
                    select(Task.id).where(Task.id == task_id, visible("task", Task.id))
                )
                is None
            ):
                raise TaskNotFound(f"task does not exist: {task_id}")
            query = select(TaskAttempt).where(TaskAttempt.task_id == task_id)
            total = await count_matches(uow.session, query)
            if after is not None:
                query = query.where(TaskAttempt.attempt_no < after)
            attempts = list(
                (
                    await uow.session.execute(
                        query.order_by(TaskAttempt.attempt_no.desc()).limit(limit + 1)
                    )
                )
                .scalars()
                .all()
            )
            next_cursor = None
            if len(attempts) > limit:
                attempts = attempts[:limit]
                next_cursor = str(attempts[-1].attempt_no)
            await uow.commit()
            return attempts, next_cursor, total

    async def claim(
        self,
        *,
        task_id: uuid.UUID,
        dispatch_generation: int,
        worker_id: str,
        lease_seconds: float | None = None,
    ) -> ClaimedAttempt | ClaimRejected:
        lease = lease_seconds or self.limits.lease_timeout_seconds
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                return ClaimRejected("task_missing")
            if is_terminal_task_state(task.state):
                return ClaimRejected("task_terminal")
            if task.dispatch_generation != dispatch_generation:
                return ClaimRejected("stale_generation")
            if task.state != TaskState.QUEUED:
                return ClaimRejected(f"state_{task.state.lower()}")
            if task.control != TaskControl.NONE:
                return ClaimRejected(f"control_{task.control}")
            if dispatch_generation > 1 and await self.reconciliation_required(uow.session, task):
                return ClaimRejected(UNKNOWN_SIDE_EFFECT_REASON)
            if self.retry_approval_required(task):
                return ClaimRejected("resend_approval_required")
            is_available = await uow.session.scalar(
                select(func.clock_timestamp() >= task.available_at)
            )
            if not is_available:
                return ClaimRejected("not_available")
            decision = await self._dependency_decision(uow.session, task)
            if not decision.ready:
                if decision.should_fail:
                    await self._fail_for_dependencies(uow.session, task, decision.reason)
                    await uow.commit()
                return ClaimRejected(decision.reason or "dependencies_waiting")
            active_attempt = await uow.session.scalar(
                select(TaskAttempt.id).where(
                    TaskAttempt.task_id == task.id,
                    TaskAttempt.state == AttemptState.RUNNING.value,
                )
            )
            if active_attempt is not None:
                return ClaimRejected("active_attempt")

            if task.kind == "live_segment.asr" and not await asr_capacity(
                uow.session, task, self.config
            ):
                # 当前消息会被确认。用新代次延迟唤醒，不创建 attempt 或占用重试额度。
                task.dispatch_generation += 1
                task.updated_at = datetime.now(UTC)
                outbox_id = await task_and_outbox(
                    uow.session,
                    task=task,
                    topic="task.dispatch",
                    outbox_payload=self._dispatch_payload(task),
                )
                outbox = await uow.session.get(Outbox, outbox_id)
                assert outbox is not None
                outbox.available_at = outbox.available_at + timedelta(
                    seconds=self.limits.heartbeat_seconds
                )
                await uow.commit()
                return ClaimRejected("asr_capacity")

            next_values = (
                await uow.session.execute(
                    select(
                        func.coalesce(func.max(TaskAttempt.fence), 0) + 1,
                        func.coalesce(func.max(TaskAttempt.attempt_no), 0) + 1,
                    ).where(TaskAttempt.task_id == task.id)
                )
            ).one()
            next_fence, attempt_no = next_values
            attempt_id = uuid.uuid4()
            await uow.session.execute(
                text(
                    """
                    INSERT INTO finintel.task_attempts(
                        id, task_id, attempt_no, worker_id, fence, state,
                        started_at, heartbeat_at, lease_expires_at,
                        dispatch_generation
                    )
                    VALUES (
                        :id, :task_id, :attempt_no, :worker_id, :fence, 'RUNNING',
                        clock_timestamp(), clock_timestamp(),
                        clock_timestamp() + (:lease_seconds * interval '1 second'),
                        :dispatch_generation
                    )
                    """
                ),
                {
                    "id": attempt_id,
                    "task_id": task.id,
                    "attempt_no": attempt_no,
                    "worker_id": worker_id,
                    "fence": next_fence,
                    "lease_seconds": lease,
                    "dispatch_generation": dispatch_generation,
                },
            )
            ensure_task_transition(task.state, TaskState.RUNNING)
            task.state = TaskState.RUNNING.value
            task.result_manifest = {
                key: value
                for key, value in task.result_manifest.items()
                if key not in ("side_effect_state", "recovery", "failure", "asr_resend_ledger_id")
            }
            task.control_reason = None
            task.updated_at = datetime.now(UTC)
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_STARTED,
                attempt_no=attempt_no,
                reason=None,
            )
            queue = task.input_manifest.get("runtime_queue")
            if not isinstance(queue, str):
                raise MissingRuntimeConfiguration("task input manifest has no runtime_queue")
            await uow.commit()
            return ClaimedAttempt(
                task_id=task.id,
                attempt_id=attempt_id,
                attempt_no=attempt_no,
                fence=next_fence,
                dispatch_generation=dispatch_generation,
                worker_id=worker_id,
                input_manifest=dict(task.input_manifest),
                priority=task.priority,
                queue=queue,
            )

    async def heartbeat(
        self,
        claim: ClaimedAttempt,
        *,
        lease_seconds: float | None = None,
    ) -> HeartbeatResult:
        lease = lease_seconds or self.limits.lease_timeout_seconds
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            if task is None:
                return HeartbeatResult(False, TaskControl.NONE, "task_missing")
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            if task.control != TaskControl.NONE:
                return HeartbeatResult(
                    False,
                    TaskControl(task.control),
                    "control_revoked",
                )
            if (
                task.state != TaskState.RUNNING
                or task.dispatch_generation != claim.dispatch_generation
            ):
                return HeartbeatResult(False, TaskControl(task.control), "task_revoked")
            if (
                attempt is None
                or attempt.state != AttemptState.RUNNING
                or attempt.fence != claim.fence
            ):
                return HeartbeatResult(False, TaskControl(task.control), "attempt_revoked")
            max_fence = await uow.session.scalar(
                select(func.max(TaskAttempt.fence)).where(TaskAttempt.task_id == task.id)
            )
            if max_fence != claim.fence:
                return HeartbeatResult(False, TaskControl(task.control), "stale_fence")
            lease_valid = await uow.session.scalar(
                select(
                    func.clock_timestamp() < func.coalesce(TaskAttempt.lease_expires_at, func.now())
                )
                .select_from(TaskAttempt)
                .where(TaskAttempt.id == claim.attempt_id)
            )
            if not lease_valid:
                return HeartbeatResult(False, TaskControl(task.control), "lease_expired")
            await uow.session.execute(
                text(
                    """
                    UPDATE finintel.task_attempts
                    SET heartbeat_at = clock_timestamp(),
                        lease_expires_at = clock_timestamp()
                            + (:lease_seconds * interval '1 second')
                    WHERE id = :attempt_id AND state = 'RUNNING'
                    """
                ),
                {"attempt_id": claim.attempt_id, "lease_seconds": lease},
            )
            await uow.commit()
            return HeartbeatResult(True, TaskControl.NONE, "ok")

    async def record_side_effect_state(
        self,
        claim: ClaimedAttempt,
        state: str,
    ) -> None:
        if state not in {"none", "not_sent", "submitted", "confirmed", "unknown"}:
            raise ValueError(f"unsupported external side-effect state: {state}")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            manifest = dict(task.result_manifest)
            manifest["side_effect_state"] = state
            task.result_manifest = manifest
            task.updated_at = datetime.now(UTC)
            await uow.commit()

    async def begin_workflow_step(self, claim: ClaimedAttempt, workflow: str, step: str) -> None:
        """持久标记一个内部模型步骤已发出，供整场持续任务崩溃恢复时判断是否未知。"""

        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            manifest = dict(task.result_manifest)
            workflows = dict(manifest.get("workflows") or {})
            state = dict(workflows.get(workflow) or {})
            inflight = list(dict.fromkeys([*(state.get("inflight") or []), step]))
            workflows[workflow] = {**state, "inflight": inflight}
            manifest["workflows"] = workflows
            manifest["side_effect_state"] = "submitted"
            task.result_manifest = manifest
            task.updated_at = datetime.now(UTC)
            await uow.commit()

    @local_transaction
    async def save_workflow_checkpoint(
        self,
        claim: ClaimedAttempt,
        workflow: str,
        step: str,
        value: dict[str, object],
        *,
        progress: Decimal | float | None = None,
        validated_run: tuple[uuid.UUID, tuple[uuid.UUID, ...]] | None = None,
    ) -> None:
        """原子保存已验证步骤结果并确认副作用；未知步骤不因其他步骤成功而被清除。"""

        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            manifest = dict(task.result_manifest)
            workflows = dict(manifest.get("workflows") or {})
            state = dict(workflows.get(workflow) or {})
            steps = dict(state.get("steps") or {})
            if validated_run is not None:
                run_id, ids = validated_run
                spec = task.input_manifest.get("semantic_inputs") or {}
                if (
                    workflow != "summary-v1"
                    or task.kind != "live.summary"
                    or task.input_manifest != claim.input_manifest
                    or spec.get("code") != "PT-010"
                    or spec.get("request_key") != step
                    or spec.get("digest") != value.get("digest")
                    or not value.get("digest")
                    or value.get("run_id") != str(run_id)
                    or not value.get("output")
                    or state.get("inflight") != [step]
                    or steps
                    or not ids
                ):
                    raise InvalidTaskInput("总结响应与在途请求不一致")
                run = await uow.session.scalar(
                    select(AgentRun)
                    .where(
                        AgentRun.id == run_id,
                        AgentRun.task_attempt_id == claim.attempt_id,
                        AgentRun.agent_kind == "PT-010",
                        AgentRun.state == "RUNNING",
                        AgentRun.finished_at.is_(None),
                    )
                    .with_for_update()
                )
                if (
                    not run
                    or run.model_snapshot.get("provider") != "deepseek"
                    or run.model_snapshot.get("role") not in ("live_analysis", "live_analysis.pro")
                    or run.model_snapshot.get("request_profile") != step.partition(":")[0]
                ):
                    raise InvalidTaskInput("总结运行归属不符")
                payments = (
                    await uow.session.execute(
                        select(
                            UsageReservation.id,
                            UsageReservation.state,
                            UsageLedger.quality,
                            UsageLedger.usage,
                            UsageLedger.provider,
                        )
                        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                        .where(UsageReservation.agent_run_id == run_id)
                    )
                ).all()
                if (
                    len(payments) != len(ids)
                    or len(set(ids)) != len(ids)
                    or {r[0] for r in payments} != set(ids)
                    or any(
                        state_name != "settled"
                        or quality not in ("reported", "estimated")
                        or provider != "deepseek"
                        or not usage
                        or usage.get("simulated") is not False
                        or usage.get("real_supplier_spend") is not True
                        or (rid == ids[-1] and usage.get("finish_reason") != "stop")
                        for rid, state_name, quality, usage, provider in payments
                    )
                ):
                    raise InvalidTaskInput("总结运行缺少完整结算凭据")
                await self._require_attempt_authority(uow.session, task, attempt, claim)
                run.state = "VALIDATED"
                run.finished_at = datetime.now(UTC)
            steps[step] = value
            inflight = [item for item in (state.get("inflight") or []) if item != step]
            workflows[workflow] = {**state, "steps": steps, "inflight": inflight}
            manifest["workflows"] = workflows
            manifest["side_effect_state"] = "submitted" if inflight else "confirmed"
            task.result_manifest = manifest
            if progress is not None:
                task.progress = Decimal(str(progress))
            task.updated_at = datetime.now(UTC)
            await uow.commit()

    async def resume_workflow(self, claim: ClaimedAttempt, workflow: str) -> None:
        """经租约恢复或人工批准的新尝试可清除旧尝试的在途标记，已存检查点不变。"""

        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            manifest = dict(task.result_manifest)
            workflows = dict(manifest.get("workflows") or {})
            state = dict(workflows.get(workflow) or {})
            if inflight := state.get("inflight"):
                workflows[workflow] = {**state, "inflight": []}
                manifest["workflows"] = workflows
                manifest["side_effect_state"] = "none"
                manifest["resumed_steps"] = list(
                    dict.fromkeys([*(manifest.get("resumed_steps") or []), *inflight])
                )
                task.result_manifest = manifest
                task.updated_at = datetime.now(UTC)
            await uow.commit()

    async def abort_workflow_step(
        self,
        claim: ClaimedAttempt,
        workflow: str,
        step: str,
        *,
        side_effect_state: str,
    ) -> None:
        """清除未形成检查点的步骤；明确已回执失败不伪造成可重放结果。"""

        if side_effect_state not in {"none", "not_sent", "confirmed"}:
            raise ValueError("abort_workflow_step only accepts settled no-result states")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            manifest = dict(task.result_manifest)
            workflows = dict(manifest.get("workflows") or {})
            state = dict(workflows.get(workflow) or {})
            inflight = [item for item in (state.get("inflight") or []) if item != step]
            workflows[workflow] = {**state, "inflight": inflight}
            manifest["workflows"] = workflows
            manifest["side_effect_state"] = "submitted" if inflight else side_effect_state
            task.result_manifest = manifest
            task.updated_at = datetime.now(UTC)
            await uow.commit()

    async def local_write_with_authority(self, claim: ClaimedAttempt, callback: Any) -> Any:
        """只允许已确认租约的本任务执行本地数据库写入，不包含外部调用。"""

        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            result = await callback(uow.session)
            await uow.commit()
            return result

    async def report_progress(
        self,
        claim: ClaimedAttempt,
        progress: Decimal | float,
    ) -> TaskView:
        progress_decimal = Decimal(str(progress))
        if not Decimal("0") <= progress_decimal <= Decimal("1"):
            raise ValueError("task progress must be between 0 and 1")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt).where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            task.progress = progress_decimal
            task.updated_at = datetime.now(UTC)
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_PROGRESS,
                attempt_no=claim.attempt_no,
                reason=None,
            )
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    async def defer_attempt(
        self,
        claim: ClaimedAttempt,
        *,
        state: TaskState,
        reason: str,
        result_manifest: dict[str, object] | None = None,
    ) -> TaskView:
        """Release the worker slot for a wait state without treating it as failure."""
        if state not in {TaskState.WAITING_BUDGET, TaskState.WAITING_AUTH}:
            raise InvalidTaskTransition("defer_attempt only supports budget or auth waits")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            assert attempt is not None
            ensure_task_transition(task.state, state)
            ensure_attempt_transition(attempt.state, AttemptState.ABORTED)
            now = datetime.now(UTC)
            task.state = state.value
            task.control_reason = reason
            task.progress = None
            task.available_at = now + timedelta(seconds=self.limits.waiting_resume_seconds)
            task.updated_at = now
            task.revision += 1
            # 等待授权或预算不能清除已提交但未确认的外部调用。
            effect = task.result_manifest.get("side_effect_state")
            waiting = dict(result_manifest or {})
            if workflows := task.result_manifest.get("workflows"):
                waiting.setdefault("workflows", workflows)
            if effect in ("submitted", "unknown"):
                waiting["side_effect_state"] = effect
            task.result_manifest = {
                **waiting,
                "wait_reason": reason,
                "published_by_fence": claim.fence,
            }
            attempt.state = AttemptState.ABORTED.value
            attempt.ended_at = now
            attempt.error = {
                "code": reason,
                "reason": state.value,
                "retryable": True,
                "side_effect_state": waiting.get("side_effect_state", "none"),
            }
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=claim.attempt_no,
                reason=reason,
            )
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    async def complete_attempt(
        self,
        claim: ClaimedAttempt,
        *,
        outcome_state: TaskState,
        result_manifest: dict[str, object],
        progress: Decimal | float = 1,
        publish: ResultPublisher | None = None,
    ) -> TaskView:
        if outcome_state not in {TaskState.SUCCESS, TaskState.PARTIAL_SUCCESS}:
            raise InvalidTaskTransition("successful completion must use SUCCESS or PARTIAL_SUCCESS")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            assert attempt is not None
            ensure_task_transition(task.state, outcome_state)
            ensure_attempt_transition(attempt.state, AttemptState.SUCCEEDED)
            if publish is not None:
                # 只允许本地数据库写入，模型和媒体处理均在进入事务前完成。
                published = await publish(uow.session, task)
                await uow.flush()
                await self._require_attempt_authority(uow.session, task, attempt, claim)
                result_manifest = {**result_manifest, **published}
            attempt.state = AttemptState.SUCCEEDED.value
            attempt.heartbeat_at = datetime.now(UTC)
            attempt.ended_at = datetime.now(UTC)
            task.state = outcome_state.value
            task.progress = Decimal(str(progress))
            task.revision += 1
            task.control_reason = None
            task.updated_at = datetime.now(UTC)
            task.result_manifest = {
                **result_manifest,
                "side_effect_state": "confirmed",
                "published_by_fence": claim.fence,
            }
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_COMPLETED,
                attempt_no=claim.attempt_no,
                reason=None,
            )
            await self._release_dependents(uow.session, task.id)
            await self._refresh_workflow_run(uow.session, task)
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    @staticmethod
    async def _released_before_send(session: AsyncSession, claim: ClaimedAttempt) -> bool:
        """只接受本次唯一、已释放的直接请求，历史未决或已结算也不能自动重发。"""
        rows = (
            await session.execute(
                select(
                    UsageReservation.state,
                    AgentRun.state,
                    UsageReservation.tool_call_id,
                    UsageLedger.id,
                )
                .select_from(reservation_runs())
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                .where(
                    TaskAttempt.task_id == claim.task_id,
                    (TaskAttempt.id == claim.attempt_id) | (UsageReservation.state != "released"),
                )
                .limit(2)
            )
        ).all()
        return len(rows) == 1 and tuple(rows[0]) == ("released", "RETRYABLE_FAILURE", None, None)

    async def fail_attempt(
        self,
        claim: ClaimedAttempt,
        *,
        code: str,
        reason: str,
        retryable: bool,
        side_effect_state: str,
        partial_result: dict[str, object] | None = None,
        retry_after_seconds: float | None = None,
    ) -> TaskView:
        if side_effect_state not in SAFE_SIDE_EFFECT_STATES | {"submitted", "unknown"}:
            raise ValueError(f"unsupported external side-effect state: {side_effect_state}")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            assert attempt is not None
            attempt.state = AttemptState.FAILED.value
            attempt.ended_at = datetime.now(UTC)
            # 异常逃逸时只收尾本次 fence 下尚未终止的运行。未知响应仍禁止重发。
            await uow.session.execute(
                update(AgentRun)
                .where(
                    AgentRun.task_attempt_id == attempt.id,
                    AgentRun.state == "RUNNING",
                    AgentRun.finished_at.is_(None),
                )
                .values(
                    state="UNKNOWN_EXTERNAL"
                    if side_effect_state in ("submitted", "unknown")
                    else "FAILED",
                    finished_at=attempt.ended_at,
                )
            )
            attempt.error = {
                "code": code,
                "reason": reason,
                "retryable": retryable,
                "side_effect_state": side_effect_state,
            }
            failure_manifest = {
                "code": code,
                "reason": reason,
                "retryable": retryable,
                "side_effect_state": side_effect_state,
            }
            # 提交前的保护标记不能覆盖适配器随后确认的拒绝。先核对同一尝试的
            # 预留与运行终态，再沿用全任务核账、次数上限和原有退避。
            if (
                retryable
                and side_effect_state == "not_sent"
                and task.result_manifest.get("side_effect_state") == "submitted"
                and not task.result_manifest.get("workflows")
                and await self._released_before_send(uow.session, claim)
            ):
                task.result_manifest = {**task.result_manifest, "side_effect_state": "not_sent"}
            attempts = task.input_manifest.get("analysis_max_attempts")
            safe_retry = (
                retryable
                and side_effect_state in SAFE_SIDE_EFFECT_STATES
                and claim.attempt_no < self.limits.retry_max_attempts
                and (type(attempts) is not int or claim.attempt_no < attempts)
                and not await self.reconciliation_required(uow.session, task)
            )
            if safe_retry:
                ensure_task_transition(task.state, TaskState.RETRY_WAITING)
                task.state = TaskState.RETRY_WAITING.value
                task.control_reason = code
                delay = max(self.retry_delay_seconds(claim), retry_after_seconds or 0)
                await uow.session.execute(
                    text(
                        """
                        UPDATE finintel.tasks
                        SET available_at = clock_timestamp()
                            + (:delay_seconds * interval '1 second')
                        WHERE id = :task_id
                        """
                    ),
                    {"task_id": task.id, "delay_seconds": delay},
                )
            elif retryable and side_effect_state not in SAFE_SIDE_EFFECT_STATES:
                ensure_task_transition(task.state, TaskState.RETRY_WAITING)
                task.state = TaskState.RETRY_WAITING.value
                task.control_reason = UNKNOWN_SIDE_EFFECT_REASON
                failure_manifest["manual_reconciliation_required"] = True
            else:
                ensure_task_transition(task.state, TaskState.FAILED)
                task.state = TaskState.FAILED.value
                task.control_reason = code
            task.progress = None
            task.revision += 1
            task.updated_at = datetime.now(UTC)
            workflows = {
                key: value for key, value in task.result_manifest.items() if key == "workflows"
            }
            task.result_manifest = {
                **workflows,
                **(partial_result or {}),
                "failure": failure_manifest,
                "published_by_fence": claim.fence,
            }
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_FAILED,
                attempt_no=claim.attempt_no,
                reason=task.control_reason,
            )
            if is_terminal_task_state(task.state):
                await self._release_dependents(uow.session, task.id)
                await self._refresh_workflow_run(uow.session, task)
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    async def finish_paused_or_cancelled(
        self,
        claim: ClaimedAttempt,
    ) -> TaskView | None:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            if task is None or attempt is None:
                return None
            if attempt.state != AttemptState.RUNNING or attempt.fence != claim.fence:
                return None
            if task.control == TaskControl.CANCEL_REQUESTED:
                ensure_attempt_transition(attempt.state, AttemptState.CANCELLED)
                ensure_task_transition(task.state, TaskState.CANCELLED)
                attempt.state = AttemptState.CANCELLED.value
                task.state = TaskState.CANCELLED.value
                reason = "cancel_requested"
            elif task.control == TaskControl.PAUSE_REQUESTED:
                ensure_attempt_transition(attempt.state, AttemptState.ABORTED)
                ensure_task_transition(task.state, TaskState.WAITING_DEPENDENCY)
                attempt.state = AttemptState.ABORTED.value
                task.state = TaskState.WAITING_DEPENDENCY.value
                task.control = TaskControl.PAUSED.value
                reason = "user_paused"
            else:
                return None
            attempt.ended_at = datetime.now(UTC)
            task.updated_at = datetime.now(UTC)
            task.control_reason = reason
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=claim.attempt_no,
                reason=reason,
            )
            if task.state == TaskState.CANCELLED:
                await self._release_dependents(uow.session, task.id)
                await self._refresh_workflow_run(uow.session, task)
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    async def cancel_superseded(
        self,
        claim: ClaimedAttempt,
        *,
        reason: str,
        side_effect_state: str = "none",
    ) -> TaskView:
        """取消输入已过期的执行，并保留本次尝试真实的外部副作用状态。"""
        if side_effect_state not in {"none", "confirmed"}:
            raise ValueError("过期取消只接受已确认的本地或外部副作用状态")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, claim.task_id)
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            await self._require_attempt_authority(uow.session, task, attempt, claim)
            assert task is not None
            assert attempt is not None
            ensure_attempt_transition(attempt.state, AttemptState.CANCELLED)
            ensure_task_transition(task.state, TaskState.CANCELLED)
            now = datetime.now(UTC)
            attempt.state = AttemptState.CANCELLED.value
            attempt.ended_at = now
            task.state = TaskState.CANCELLED.value
            task.control_reason = "input_superseded"
            task.progress = None
            task.revision += 1
            task.updated_at = now
            task.result_manifest = {
                **(task.result_manifest or {}),
                "superseded": True,
                "reason": reason[:200],
                "side_effect_state": side_effect_state,
                "published_by_fence": claim.fence,
            }
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=claim.attempt_no,
                reason="input_superseded",
            )
            await self._release_dependents(uow.session, task.id)
            await self._refresh_workflow_run(uow.session, task)
            await uow.commit()
            return TaskView(task=task, attempt_no=claim.attempt_no)

    async def request_pause(
        self,
        task_id: uuid.UUID,
        *,
        reason: str,
    ) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                raise TaskNotFound(f"task does not exist: {task_id}")
            if is_terminal_task_state(task.state):
                return TaskView(task=task, attempt_no=0)
            if self.retry_approval_required(task):
                raise TaskControlRevoked("待核验重发的任务不可暂停")
            if task.control == TaskControl.PAUSED:
                return TaskView(task=task, attempt_no=0)
            if task.state == TaskState.RUNNING:
                task.control = TaskControl.PAUSE_REQUESTED.value
            else:
                if task.state != TaskState.WAITING_AUTH:
                    ensure_task_transition(task.state, TaskState.WAITING_DEPENDENCY)
                    task.state = TaskState.WAITING_DEPENDENCY.value
                task.control = TaskControl.PAUSED.value
            task.control_reason = reason
            task.updated_at = datetime.now(UTC)
            attempt_no = await self._latest_attempt_no(uow.session, task.id)
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=attempt_no,
                reason=reason,
            )
            await uow.commit()
            return TaskView(task=task, attempt_no=attempt_no)

    async def resume(
        self,
        task_id: uuid.UUID,
    ) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                raise TaskNotFound(f"task does not exist: {task_id}")
            if task.control not in {
                TaskControl.PAUSED.value,
                TaskControl.PAUSE_REQUESTED.value,
            }:
                attempt_no = await self._latest_attempt_no(uow.session, task.id)
                return TaskView(
                    task=task,
                    attempt_no=attempt_no,
                )
            if await self.reconciliation_required(uow.session, task):
                raise TaskControlRevoked("external effect requires reconciliation before resume")
            task.control = TaskControl.NONE.value
            task.control_reason = None
            task.updated_at = datetime.now(UTC)
            if task.state == TaskState.WAITING_AUTH:
                attempt_no = await self._latest_attempt_no(uow.session, task.id)
                await self._append_task_event(
                    uow.session,
                    task,
                    EventTopic.TASK_UPDATED,
                    attempt_no=attempt_no,
                    reason="awaiting_authorization",
                )
                await uow.commit()
                return TaskView(task=task, attempt_no=attempt_no)
            decision = await self._dependency_decision(uow.session, task)
            if decision.should_fail:
                await self._fail_for_dependencies(uow.session, task, decision.reason)
            elif decision.ready:
                await self._queue_task_locked(
                    uow.session,
                    task,
                    reason="user_resumed",
                )
            else:
                if task.state != TaskState.WAITING_DEPENDENCY:
                    ensure_task_transition(task.state, TaskState.WAITING_DEPENDENCY)
                    task.state = TaskState.WAITING_DEPENDENCY.value
                await self._append_task_event(
                    uow.session,
                    task,
                    EventTopic.TASK_UPDATED,
                    attempt_no=await self._latest_attempt_no(uow.session, task.id),
                    reason="user_resumed",
                )
            attempt_no = await self._latest_attempt_no(uow.session, task.id)
            await uow.commit()
            return TaskView(
                task=task,
                attempt_no=attempt_no,
            )

    async def request_cancel(
        self,
        task_id: uuid.UUID,
        *,
        reason: str,
    ) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                raise TaskNotFound(f"task does not exist: {task_id}")
            if is_terminal_task_state(task.state):
                return TaskView(
                    task=task,
                    attempt_no=await self._latest_attempt_no(uow.session, task.id),
                )
            task.control = TaskControl.CANCEL_REQUESTED.value
            task.control_reason = reason
            task.updated_at = datetime.now(UTC)
            if task.state != TaskState.RUNNING:
                ensure_task_transition(task.state, TaskState.CANCELLED)
                task.state = TaskState.CANCELLED.value
            attempt_no = await self._latest_attempt_no(uow.session, task.id)
            await uow.flush()
            await self._append_task_event(
                uow.session,
                task,
                EventTopic.TASK_UPDATED,
                attempt_no=attempt_no,
                reason=reason,
            )
            if task.state == TaskState.CANCELLED:
                await self._release_dependents(uow.session, task.id)
                await self._refresh_workflow_run(uow.session, task)
            await uow.commit()
            return TaskView(task=task, attempt_no=attempt_no)

    async def retry_now(self, task_id: uuid.UUID) -> TaskView:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                raise TaskNotFound(f"task does not exist: {task_id}")
            if task.state != TaskState.RETRY_WAITING:
                raise InvalidTaskTransition("only RETRY_WAITING tasks can be retried in place")
            if await self.reconciliation_required(uow.session, task):
                raise TaskControlRevoked(
                    "unknown external side effect requires reconciliation before retry"
                )
            await self._queue_task_locked(uow.session, task, reason="manual_retry")
            attempt_no = await self._latest_attempt_no(uow.session, task.id)
            await uow.commit()
            return TaskView(task=task, attempt_no=attempt_no)

    async def rerun_checkpointed_failure(self, task_id: uuid.UUID) -> TaskView:
        """以新任务身份恢复已确认副作用的失败工作流，不重放已存模型步骤。"""

        task = await self.get_task(task_id)
        source = task.task
        failure = (source.result_manifest or {}).get("failure") or {}
        workflows = (source.result_manifest or {}).get("workflows") or {}
        if source.state != TaskState.FAILED.value or not workflows:
            raise InvalidTaskTransition("only checkpointed failed workflows can be recovered")
        if failure.get("side_effect_state") not in {"none", "not_sent", "confirmed"}:
            raise TaskControlRevoked("unknown external side effect requires reconciliation")
        inputs = dict(source.input_manifest)
        inputs["resume_workflows"] = workflows
        return await self.create_task(
            TaskDraft(
                kind=source.kind,
                queue=str(inputs["runtime_queue"]),
                workflow_key=str(source.workflow_key),
                workflow_version=str(source.workflow_version),
                scope_key=str(inputs["scope_key"]),
                node_id=str(inputs["node_id"]),
                semantic_inputs=dict(inputs["semantic_inputs"]),
                config_signature=str(inputs["config_signature"]),
                input_manifest=inputs,
                priority=source.priority,
                content_id=source.content_id,
                rerun_generation=2 if source.rerun_of_task_id is not None else 1,
                external_side_effects=bool(inputs.get("external_side_effects")),
                handler=str(inputs["runtime_handler"]),
            )
        )

    async def approve_reconciled_retry(
        self,
        task_id: uuid.UUID,
        *,
        ledger_id: uuid.UUID,
        evidence: str,
    ) -> TaskView:
        """在人工对账并确认费用后，为同一任务登记一次明确的重发批准。"""
        if not evidence.strip():
            raise ValueError("人工对账必须保留核对依据")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await self._lock_task(uow.session, task_id)
            if task is None:
                raise TaskNotFound("task does not exist")
            if task.state != TaskState.RETRY_WAITING or task.control != TaskControl.NONE.value:
                raise InvalidTaskTransition("仅等待核对的任务可批准重发")
            latest_attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(TaskAttempt.task_id == task.id)
                .order_by(TaskAttempt.attempt_no.desc())
                .limit(1)
            )
            proof = await uow.session.scalar(
                select(UsageLedger)
                .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .where(
                    UsageLedger.id == ledger_id,
                    AgentRun.task_attempt_id == (latest_attempt.id if latest_attempt else None),
                    UsageLedger.quality == "reconciled",
                    UsageReservation.state == "settled",
                    UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
                )
            )
            if proof is None:
                raise TaskControlRevoked("缺少本次尝试的真实费用对账凭据")
            key = "asr_resend_ledger_id" if task.kind == "live_segment.asr" else "resend_ledger_id"
            task.result_manifest = {**(task.result_manifest or {}), key: str(ledger_id)}
            task.revision += 1
            uow.session.add(
                AuditLog(
                    actor="operator",
                    operation="live.retry_approved",
                    object_id=task.id,
                    changes={
                        "ledger_id": str(ledger_id),
                        "evidence": evidence.strip()[:500],
                    },
                )
            )
            await self._queue_task_locked(uow.session, task, reason="manual_reconciled_retry")
            await uow.commit()
            return TaskView(
                task=task,
                attempt_no=latest_attempt.attempt_no if latest_attempt else 0,
            )

    async def rerun(
        self,
        task_id: uuid.UUID,
        *,
        stage: str,
        use_latest_config: bool,
        reason: str,
        request_key: str | None = None,
    ) -> TaskView:
        source = await self.get_task(task_id)
        if source.task.kind.startswith("prompt.test"):
            raise RerunNotAllowed("提示词评测须在提示词工程重新选择样本并确认费用范围")
        if source.task.kind in LIVE_TASK_KINDS:
            raise RerunNotAllowed("直播任务不支持手动重跑。")
        if not is_terminal_task_state(source.task.state):
            raise RerunNotAllowed("only a terminal task can be rerun")
        async with self.database.session() as session:
            if await self.reconciliation_required(session, source.task):
                raise RerunNotAllowed("external effect requires reconciliation before rerun")
        request_digest = hashlib.sha256(
            json.dumps(
                {
                    "reason": reason,
                    "stage": stage,
                    "use_latest_config": use_latest_config,
                },
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
        ).hexdigest()
        if request_key is not None:
            existing = await self._rerun_by_request_key(task_id, request_key)
            if existing is not None:
                if existing.input_manifest.get("api_request_digest") != request_digest:
                    raise IdempotencyConflict(
                        "the idempotency key was already used for another rerun request"
                    )
                return await self.get_task(existing.id)
        node_id = str(source.task.input_manifest.get("node_id", source.task.kind))
        if stage not in {source.task.kind, node_id}:
            raise InvalidTaskInput(f"stage {stage} does not match {node_id}")
        manifest = dict(source.task.input_manifest)
        manifest["rerun_reason"] = reason
        manifest["use_latest_config"] = use_latest_config
        if request_key is not None:
            manifest["api_request_key"] = request_key
            manifest["api_request_digest"] = request_digest
        rerun_count = await self._count_reruns(task_id)
        draft = TaskDraft(
            kind=source.task.kind,
            queue=str(manifest.get("runtime_queue", "")),
            workflow_key=source.task.workflow_key or "rerun",
            workflow_version=source.task.workflow_version or "1",
            scope_key=str(manifest.get("scope_key", uuid.uuid4())),
            node_id=node_id,
            semantic_inputs={
                "rerun_of": str(task_id),
                "request_key": request_key or f"rerun-{rerun_count + 1}",
                "request_digest": request_digest,
            },
            config_signature=(
                "latest" if use_latest_config else str(manifest.get("config_signature", "frozen"))
            ),
            input_manifest=manifest,
            priority=source.task.priority,
            content_id=source.task.content_id,
            workflow_run_id=None,
            rerun_generation=rerun_count + 1,
            external_side_effects=bool(manifest.get("external_side_effects", False)),
            handler=str(manifest.get("runtime_handler", "fake")),
        )
        return await self._create_task_transaction(
            draft,
            dependency_ids=(),
            join_policy=JoinPolicy.SUCCESS,
            rerun_of_task_id=task_id,
        )

    async def release_authorized_tasks(
        self, sessions: PlatformSessions, platform: Platform, *, limit: int = 100
    ) -> int:
        """仅由 Collector 调用。一批任务共用一次短时复验，不在事务内等待平台。"""
        if limit < 1:
            return 0
        candidates: list[tuple[uuid.UUID, int]] = []
        async with self.database.session() as db:
            # 未决费用不应占用恢复名额，也不应单独触发平台复验。
            waiting = await db.stream_scalars(
                select(Task)
                .where(
                    Task.state == TaskState.WAITING_AUTH.value,
                    Task.control == TaskControl.NONE.value,
                    Task.result_manifest["auth_platform"].astext == platform,
                    Task.available_at <= func.clock_timestamp(),
                )
                .order_by(Task.available_at, Task.id)
                .execution_options(yield_per=100)
            )
            try:
                async for candidate in waiting:
                    if not await self.reconciliation_required(db, candidate):
                        candidates.append((candidate.id, candidate.revision))
                        if len(candidates) >= limit:
                            break
            finally:
                await waiting.close()
        if not candidates:
            return 0
        try:
            lease = await sessions.acquire(platform, force=True)
        except SessionBlocked:
            return 0
        record = await sessions.store.active(platform)
        if not record or not sessions.current(lease, record):
            return 0
        queued = 0
        for task_id, revision in candidates:
            async with UnitOfWork(self.database.session_factory) as uow:
                db = uow.session
                task = await self._lock_task(db, task_id)
                if (
                    not task
                    or task.revision != revision
                    or task.state != TaskState.WAITING_AUTH
                    or task.control != TaskControl.NONE
                    or task.result_manifest.get("auth_platform") != platform
                    or await self.reconciliation_required(db, task)
                ):
                    continue
                decision = await self._dependency_decision(db, task)
                if decision.should_fail:
                    await self._fail_for_dependencies(db, task, decision.reason)
                elif decision.ready:
                    # 和撤销、扫码确认共用平台锁。应用连接只查元数据。
                    await db.execute(
                        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                        {"key": f"finintel.scan.{platform}"},
                    )
                    valid = await db.scalar(
                        select(PlatformCredential.id).where(
                            PlatformCredential.id == record.id,
                            PlatformCredential.platform == platform,
                            PlatformCredential.revoked_at.is_(None),
                            PlatformCredential.state == "VALID",
                            PlatformCredential.checked_at == record.checked_at,
                            func.clock_timestamp() >= task.available_at,
                        )
                    )
                    if not valid or not sessions.current(lease, record):
                        break
                    await self._queue_task_locked(db, task, reason="platform_auth_verified")
                    queued += 1
                await uow.commit()
        return queued

    async def _lock_waiting_candidate(
        self, session: AsyncSession, task_id: uuid.UUID
    ) -> Task | None:
        # 仅到期扫描允许跳过争用行，后续轮次会重新检查，避免阻塞同批其他待办。
        return await session.scalar(
            select(Task).where(Task.id == task_id).with_for_update(skip_locked=True)
        )

    async def release_waiting_tasks(self, *, limit: int = 100) -> int:
        """Scheduler entry point; never waits inside a worker slot."""
        candidates = await self._waiting_task_ids(limit=limit)
        queued = 0
        for task_id in candidates:
            async with UnitOfWork(self.database.session_factory) as uow:
                task = await self._lock_waiting_candidate(uow.session, task_id)
                if task is None or task.control != TaskControl.NONE:
                    continue
                if self.retry_approval_required(task) or await self.reconciliation_required(
                    uow.session, task
                ):
                    continue
                due = await uow.session.scalar(select(func.clock_timestamp() >= task.available_at))
                if not due:
                    continue
                decision = await self._dependency_decision(uow.session, task)
                if decision.should_fail:
                    await self._fail_for_dependencies(uow.session, task, decision.reason)
                elif (
                    decision.ready
                    and task.state
                    in {
                        TaskState.PENDING.value,
                        TaskState.WAITING_DEPENDENCY.value,
                        TaskState.WAITING_BUDGET.value,
                        TaskState.WAITING_AUTH.value,
                        TaskState.RETRY_WAITING.value,
                    }
                    and (
                        task.state != TaskState.WAITING_AUTH.value
                        or task.result_manifest.get("wait_reason") == "analysis_model_unavailable"
                    )
                ):
                    await self._queue_task_locked(
                        uow.session,
                        task,
                        reason=(
                            "budget_resume_gate"
                            if task.state == TaskState.WAITING_BUDGET.value
                            else "analysis_model_retry"
                            if task.state == TaskState.WAITING_AUTH.value
                            else "dependencies_ready"
                        ),
                    )
                    queued += 1
                await uow.commit()
        return queued

    async def seal_barrier(
        self,
        barrier_id: uuid.UUID,
        *,
        coverage_manifest: dict[str, object],
    ) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            barrier = await uow.session.scalar(
                select(WorkflowBarrier).where(WorkflowBarrier.id == barrier_id).with_for_update()
            )
            if barrier is None:
                raise TaskNotFound(f"barrier does not exist: {barrier_id}")
            if barrier.released_at is not None:
                raise InvalidTaskInput("a released barrier cannot be resealed")
            barrier.sealed = True
            barrier.coverage_manifest = coverage_manifest
            await uow.commit()

    async def release_barrier(
        self,
        barrier_id: uuid.UUID,
        *,
        join_policy: JoinPolicy,
    ) -> bool:
        async with UnitOfWork(self.database.session_factory) as uow:
            allowed, _reason = await barrier_can_release(
                uow.session,
                barrier_id,
                join_policy=join_policy.value,
            )
            if not allowed:
                await uow.rollback()
                return False
            barrier = await uow.session.get(WorkflowBarrier, barrier_id)
            if barrier is None:
                raise TaskNotFound(f"barrier does not exist: {barrier_id}")
            if barrier.released_at is None:
                barrier.released_at = datetime.now(UTC)
            await uow.commit()
            return True

    def retry_delay_seconds(self, claim: ClaimedAttempt) -> float:
        index = min(claim.attempt_no - 1, len(self.limits.retry_delays_seconds) - 1)
        base = self.limits.retry_delays_seconds[index]
        jitter = self.limits.retry_jitter_percent / 100
        # Deterministic per task/attempt keeps tests reproducible without a fake clock.
        randomizer = random.Random(f"{claim.task_id}:{claim.attempt_no}")
        return base * (1 + randomizer.uniform(-jitter, jitter))

    async def _waiting_task_ids(self, *, limit: int) -> list[uuid.UUID]:
        async with UnitOfWork(self.database.session_factory) as uow:
            rows = (
                (
                    await uow.session.execute(
                        select(Task.id)
                        .where(
                            Task.state.in_(
                                (
                                    TaskState.PENDING.value,
                                    TaskState.WAITING_DEPENDENCY.value,
                                    TaskState.WAITING_BUDGET.value,
                                    TaskState.WAITING_AUTH.value,
                                    TaskState.RETRY_WAITING.value,
                                )
                            ),
                            Task.control == TaskControl.NONE.value,
                            Task.available_at <= func.clock_timestamp(),
                            or_(
                                Task.state != TaskState.RETRY_WAITING.value,
                                Task.control_reason.is_(None),
                                Task.control_reason != UNKNOWN_SIDE_EFFECT_REASON,
                            ),
                            or_(
                                Task.state != TaskState.WAITING_AUTH.value,
                                Task.result_manifest["wait_reason"].astext
                                == "analysis_model_unavailable",
                            ),
                        )
                        .order_by(Task.priority.desc(), Task.available_at, Task.id)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            await uow.commit()
            return list(rows)

    async def _queue_task_locked(
        self,
        session: AsyncSession,
        task: Task,
        *,
        reason: str,
    ) -> None:
        if task.control != TaskControl.NONE:
            raise TaskControlRevoked("a controlled task cannot be queued")
        if self.retry_approval_required(task):
            raise TaskControlRevoked("费用对账后仍需显式确认重发")
        if task.state not in {
            TaskState.PENDING.value,
            TaskState.WAITING_DEPENDENCY.value,
            TaskState.WAITING_BUDGET.value,
            TaskState.WAITING_AUTH.value,
            TaskState.RETRY_WAITING.value,
            TaskState.QUEUED.value,
        }:
            raise InvalidTaskTransition(f"task state {task.state} cannot be queued")
        if task.state == TaskState.QUEUED.value:
            return
        ensure_task_transition(task.state, TaskState.QUEUED)
        task.state = TaskState.QUEUED.value
        task.control_reason = None
        task.dispatch_generation += 1
        # 立即入队与领取必须使用同一个时钟，避免消息到达时尚不可领取。
        task.available_at = (await session.execute(select(func.clock_timestamp()))).scalar_one()
        task.updated_at = task.available_at
        await task_and_outbox(
            session,
            task=task,
            topic="task.dispatch",
            outbox_payload=self._dispatch_payload(task),
        )
        await self._append_task_event(
            session,
            task,
            EventTopic.TASK_UPDATED,
            attempt_no=await self._latest_attempt_no(session, task.id),
            reason=reason,
        )

    async def _release_dependents(
        self,
        session: AsyncSession,
        source_task_id: uuid.UUID,
    ) -> None:
        dependents = (
            (
                await session.execute(
                    select(Task.id)
                    .join(TaskDependency, TaskDependency.task_id == Task.id)
                    .where(TaskDependency.depends_on_id == source_task_id)
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        for dependent_id in dependents:
            dependent = await self._lock_task(session, dependent_id)
            if dependent is None or dependent.control != TaskControl.NONE:
                continue
            if dependent.state not in {
                TaskState.PENDING.value,
                TaskState.WAITING_DEPENDENCY.value,
            }:
                continue
            if await self.reconciliation_required(session, dependent):
                continue
            decision = await self._dependency_decision(session, dependent)
            if decision.should_fail:
                await self._fail_for_dependencies(session, dependent, decision.reason)
            elif decision.ready:
                await self._queue_task_locked(
                    session,
                    dependent,
                    reason="dependencies_ready",
                )

    async def _dependency_decision(
        self,
        session: AsyncSession,
        task: Task,
    ) -> DependencyDecision:
        rows = (
            await session.execute(
                select(
                    TaskDependency.join_policy,
                    Task.id,
                    Task.state,
                    Task.result_manifest,
                )
                .join(Task, Task.id == TaskDependency.depends_on_id)
                .where(TaskDependency.task_id == task.id)
            )
        ).all()
        if not rows:
            return DependencyDecision(True)

        policies: dict[JoinPolicy, list[tuple[str, dict[str, object]]]] = {
            policy: [] for policy in JoinPolicy
        }
        for policy_raw, _, state, result_manifest in rows:
            policies[JoinPolicy(policy_raw)].append((state, dict(result_manifest)))
        for policy, dependencies in policies.items():
            if not dependencies:
                continue
            states = [state for state, _ in dependencies]
            terminal = all(is_terminal_task_state(state) for state in states)
            if policy == JoinPolicy.SUCCESS:
                if not terminal:
                    return DependencyDecision(False, reason="success_dependencies_active")
                if any(state != TaskState.SUCCESS.value for state in states):
                    return DependencyDecision(
                        False,
                        should_fail=True,
                        reason="success_dependency_not_successful",
                    )
            elif policy == JoinPolicy.TERMINAL_AVAILABLE:
                if not terminal:
                    barrier_decision = await self._barrier_deadline_decision(session, task)
                    if barrier_decision is not None:
                        return barrier_decision
                    return DependencyDecision(
                        False,
                        reason="terminal_available_dependencies_active",
                    )
                coverage = self._terminal_available_coverage(
                    task,
                    dependencies,
                )
                if not coverage.ready:
                    return coverage
            elif policy == JoinPolicy.FINALLY and not terminal:
                return DependencyDecision(False, reason="finally_dependencies_active")
        return DependencyDecision(True)

    @staticmethod
    def _terminal_available_coverage(
        task: Task,
        dependencies: list[tuple[str, dict[str, object]]],
    ) -> DependencyDecision:
        states = [state for state, _ in dependencies]
        if all(state == TaskState.SUCCESS.value for state in states):
            return DependencyDecision(True)
        if all(
            state in {TaskState.SUCCESS.value, TaskState.PARTIAL_SUCCESS.value} for state in states
        ) and all(
            state == TaskState.SUCCESS.value or isinstance(manifest.get("missing_inputs"), list)
            for state, manifest in dependencies
        ):
            return DependencyDecision(True)
        coverage = task.input_manifest.get("coverage_manifest")
        if not isinstance(coverage, dict):
            return DependencyDecision(
                False,
                should_fail=True,
                reason="terminal_available_requires_coverage_manifest",
            )
        usable = coverage.get("usable_inputs")
        if "missing_inputs" not in coverage or not isinstance(usable, list):
            return DependencyDecision(
                False,
                should_fail=True,
                reason="terminal_available_requires_explicit_coverage",
            )
        if not usable:
            return DependencyDecision(
                False,
                should_fail=True,
                reason="terminal_available_no_usable_input",
            )
        return DependencyDecision(True)

    async def _barrier_deadline_decision(
        self,
        session: AsyncSession,
        task: Task,
    ) -> DependencyDecision | None:
        barrier_ids_raw = task.input_manifest.get("fanin_barriers", [])
        if not isinstance(barrier_ids_raw, list):
            return None
        barrier_ids: list[uuid.UUID] = []
        for value in barrier_ids_raw:
            if isinstance(value, str):
                try:
                    barrier_ids.append(uuid.UUID(value))
                except ValueError:
                    continue
        if not barrier_ids:
            return None
        barriers = list(
            (
                await session.execute(
                    select(WorkflowBarrier).where(WorkflowBarrier.id.in_(barrier_ids))
                )
            )
            .scalars()
            .all()
        )
        if len(barriers) != len(barrier_ids):
            return DependencyDecision(
                False,
                should_fail=True,
                reason="fanin_barrier_missing",
            )
        for barrier in barriers:
            if not barrier.sealed:
                return DependencyDecision(False, reason="fanin_barrier_not_sealed")
            deadline_reached = await session.scalar(
                select(
                    WorkflowBarrier.deadline_at.is_not(None)
                    & (func.clock_timestamp() >= func.coalesce(barrier.deadline_at, func.now()))
                )
            )
            if not deadline_reached:
                return DependencyDecision(False, reason="fanin_barrier_waiting")
            coverage = barrier.coverage_manifest
            if "usable_inputs" not in coverage or "missing_inputs" not in coverage:
                return DependencyDecision(
                    False,
                    should_fail=True,
                    reason="fanin_barrier_missing_coverage_manifest",
                )
            usable_inputs = coverage.get("usable_inputs")
            if not isinstance(usable_inputs, list) or not usable_inputs:
                return DependencyDecision(
                    False,
                    should_fail=True,
                    reason="fanin_barrier_no_usable_input",
                )
        return DependencyDecision(True)

    async def _fail_for_dependencies(
        self,
        session: AsyncSession,
        task: Task,
        reason: str | None,
    ) -> None:
        if is_terminal_task_state(task.state):
            return
        ensure_task_transition(task.state, TaskState.FAILED)
        task.state = TaskState.FAILED.value
        task.control_reason = reason or "dependency_failed"
        task.result_manifest = {
            "failure": {
                "code": "DEPENDENCY_UNAVAILABLE",
                "reason": task.control_reason,
                "retryable": False,
                "side_effect_state": "none",
            }
        }
        task.revision += 1
        task.updated_at = datetime.now(UTC)
        await session.flush()
        await self._append_task_event(
            session,
            task,
            EventTopic.TASK_FAILED,
            attempt_no=await self._latest_attempt_no(session, task.id),
            reason=task.control_reason,
        )
        await self._release_dependents(session, task.id)

    async def _require_attempt_authority(
        self,
        session: AsyncSession,
        task: Task | None,
        attempt: TaskAttempt | None,
        claim: ClaimedAttempt,
    ) -> None:
        if task is None:
            raise TaskNotFound("task no longer exists")
        if attempt is None:
            raise AttemptNotFound("attempt no longer exists")
        if task.dispatch_generation != claim.dispatch_generation:
            raise StaleDispatchGeneration("dispatch generation is no longer current")
        if task.control != TaskControl.NONE:
            raise TaskControlRevoked(f"task control is {task.control}")
        if task.state != TaskState.RUNNING:
            raise InvalidTaskTransition(f"task is not RUNNING: {task.state}")
        if attempt.state != AttemptState.RUNNING:
            raise InvalidAttemptTransition(f"attempt is not RUNNING: {attempt.state}")
        if attempt.fence != claim.fence:
            raise StaleFence("attempt fence is no longer current")
        max_fence = await session.scalar(
            select(func.max(TaskAttempt.fence)).where(TaskAttempt.task_id == task.id)
        )
        if max_fence != claim.fence:
            raise StaleFence("a newer attempt fence already exists")
        lease_valid = await session.scalar(
            select(func.clock_timestamp() < func.coalesce(TaskAttempt.lease_expires_at, func.now()))
            .select_from(TaskAttempt)
            .where(TaskAttempt.id == claim.attempt_id)
        )
        if not lease_valid:
            raise LeaseExpired("attempt lease has expired")

    async def _append_task_event(
        self,
        session: AsyncSession,
        task: Task,
        topic: EventTopic,
        *,
        attempt_no: int,
        reason: str | None,
    ) -> DomainEvent:
        payload = TaskPayload(
            task_id=task.id,
            state=TaskState(task.state),
            attempt_no=attempt_no,
            progress=None if task.progress is None else float(task.progress),
            reason=reason,
        )
        event = await self.events.append(
            session,
            topic=topic,
            object_id=task.id,
            payload=payload.model_dump(mode="json"),
        )
        # 新下播总结按节点生成，父节点要等子节点终态后才能排入。
        # 通知与任务状态在同一事务提交，避免轮询空档延长整条关键路径。
        if task.kind in (
            "live.summary",
            "live_segment.asr",
            "live_segment.correct",
            "transcript.reading_layout",
        ) and is_terminal_task_state(task.state):
            await notify_summary_transition(session, task.content_id, task.kind)
        return event

    async def _refresh_workflow_run(
        self,
        session: AsyncSession,
        task: Task,
    ) -> None:
        if task.workflow_run_id is None:
            return
        scope = Task.workflow_run_id == task.workflow_run_id
        states = list(await session.scalars(select(Task.state).where(scope)))
        if not states or not all(is_terminal_task_state(state) for state in states):
            return
        if any(state in ("FAILED", "PARTIAL_SUCCESS") for state in states):
            # 只对已收尾的混合工作流核验交付，其他工作流不能抵销本次失败。
            state_expr = case(
                (recovered_failure_clause(same_workflow=True), "SUCCESS"), else_=center_state()
            )
            states = list(await session.scalars(select(state_expr).where(scope)))
            if not states or not all(is_terminal_task_state(state) for state in states):
                return
        workflow_run = await session.scalar(
            select(WorkflowRun).where(WorkflowRun.id == task.workflow_run_id).with_for_update()
        )
        if workflow_run is None:
            return
        if all(state == TaskState.SUCCESS.value for state in states):
            workflow_run.state = "SUCCESS"
        elif all(state == TaskState.CANCELLED.value for state in states):
            workflow_run.state = "CANCELLED"
        elif all(state in {TaskState.FAILED.value, TaskState.CANCELLED.value} for state in states):
            workflow_run.state = "FAILED"
        else:
            workflow_run.state = "PARTIAL_SUCCESS"
        workflow_run.updated_at = datetime.now(UTC)

    async def _lock_task(self, session: AsyncSession, task_id: uuid.UUID) -> Task | None:
        return await session.scalar(select(Task).where(Task.id == task_id).with_for_update())

    @staticmethod
    def _dispatch_payload(task: Task) -> dict[str, object]:
        return {
            "task_id": str(task.id),
            "dispatch_generation": task.dispatch_generation,
        }

    @staticmethod
    async def _latest_attempt_no(session: AsyncSession, task_id: uuid.UUID) -> int:
        value = await session.scalar(
            select(func.coalesce(func.max(TaskAttempt.attempt_no), 0)).where(
                TaskAttempt.task_id == task_id
            )
        )
        return int(value or 0)

    async def _get_task_by_idempotency_key(self, key: str) -> Task | None:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await uow.session.scalar(select(Task).where(Task.idempotency_key == key))
            await uow.commit()
            return task

    async def _count_reruns(self, task_id: uuid.UUID) -> int:
        async with UnitOfWork(self.database.session_factory) as uow:
            count = await uow.session.scalar(
                select(func.count()).select_from(Task).where(Task.rerun_of_task_id == task_id)
            )
            await uow.commit()
            return int(count or 0)

    async def _rerun_by_request_key(
        self,
        source_task_id: uuid.UUID,
        request_key: str,
    ) -> Task | None:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await uow.session.scalar(
                select(Task).where(
                    Task.rerun_of_task_id == source_task_id,
                    Task.input_manifest["api_request_key"].astext == request_key,
                )
            )
            await uow.commit()
            return task


__all__ = [
    "ACTIVE_TASK_STATES",
    "UNKNOWN_SIDE_EFFECT_REASON",
    "ClaimRejected",
    "ClaimedAttempt",
    "DependencyDecision",
    "HeartbeatResult",
    "TaskDraft",
    "TaskRuntime",
    "TaskView",
]
