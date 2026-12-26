"""直播五阶段业务巡检。仅读取 Worker 扫描证据、业务任务、租约及费用预留。"""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaHold,
    MediaSegment,
    NoticeObservation,
    PlatformAccount,
    RecordingRun,
    Report,
    Setting,
    Task,
    TaskAttempt,
    TaskDependency,
    ToolCall,
    TranscriptSegment,
    UsageReservation,
)
from finintel.live_health import unknown_hold_clause
from finintel.live_policy import STAGES, STANDARD_KEY, Stage, _eligible, authorized_session
from finintel.notices import Signal
from finintel.pipeline_observation import REGISTRY, SCOPE
from finintel.recording.retirement import recording_files_retired, session_processing_blocked
from finintel.runtime.states import TASK_TERMINAL_STATES
from finintel.task_stages import STAGE_LABELS, STAGE_SOURCE_KINDS, task_stage_expr
from finintel.timeline.closeout import pending_archive, pending_audio, pending_text

_GRACE = timedelta(seconds=90)
_STARTED = datetime.now(UTC)
_NAMES = {stage: STAGE_LABELS[kind] for kind, stage in STAGES.items()}


async def _billing(db: AsyncSession, now: datetime) -> list[Signal]:
    # 每个预留一行，不连接日月预算或把范围限于当前可见的场次、最近一次尝试。
    query = (
        select(UsageReservation.id, UsageReservation.state, Task.id)
        .select_from(UsageReservation)
        .outerjoin(ToolCall, ToolCall.id == UsageReservation.tool_call_id)
        .outerjoin(
            AgentRun,
            AgentRun.id == func.coalesce(UsageReservation.agent_run_id, ToolCall.agent_run_id),
        )
        .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .outerjoin(Task, Task.id == TaskAttempt.task_id)
        .where(
            or_(
                UsageReservation.state == "unknown",
                and_(
                    UsageReservation.state == "submitted",
                    or_(
                        Task.state.in_(TASK_TERMINAL_STATES),
                        TaskAttempt.state != "RUNNING",
                        TaskAttempt.lease_expires_at <= now,
                        AgentRun.finished_at.is_not(None),
                    ),
                ),
            )
        )
    )
    signals = []
    for reservation, state, task in await db.execute(query):
        unknown = state == "unknown"
        signals.append(
            Signal(
                key=f"pipeline.billing.{reservation}",
                reason="BILLING_UNKNOWN" if unknown else "BILLING_UNSETTLED",
                severity="critical" if unknown else "warning",
                title="调用费用待对账" if unknown else "外部调用仍未结算",
                body=(
                    "调用结果或费用尚未确认，请核对该笔预留与供应商账单。"
                    if unknown
                    else "调用已结束或执行租约已过期，费用仍在等待结算，请复核。"
                ),
                target="billing",
                object_id=task,
                evidence=f"{reservation}:{state}",
            )
        )
    return signals


_WAITING = {
    "WAITING_AUTH": ("PIPELINE_WAITING_AUTH", "等待授权", "请检查任务所需的授权及服务配置。"),
    "WAITING_BUDGET": ("PIPELINE_WAITING_BUDGET", "等待预算", "请核对任务的费用和预算准入状态。"),
    "WAITING_DEPENDENCY": (
        "PIPELINE_WAITING_DEPENDENCY",
        "等待依赖",
        "请检查前置任务的结果和依赖条件。",
    ),
}


async def _tasks(db: AsyncSession, now: datetime) -> list[Signal]:
    """激活的业务任务只检查最老的同场同阶段阻塞。正常重试、暂停及在途执行除外。"""
    stage = task_stage_expr()
    cutoff = now - _GRACE
    prerequisite = aliased(Task)
    active_parent = (
        select(TaskDependency.task_id)
        .join(prerequisite, prerequisite.id == TaskDependency.depends_on_id)
        .where(TaskDependency.task_id == Task.id, prerequisite.state.not_in(TASK_TERMINAL_STATES))
        .correlate(Task)
        .exists()
    )
    other = aliased(Task)
    moving = (
        select(other.id)
        .where(
            other.content_id == Task.content_id,
            other.updated_at > cutoff,
            other.state.in_(("RUNNING", "SUCCESS", "PARTIAL_SUCCESS")),
            task_stage_expr(other) == stage,
        )
        .correlate(Task)
        .exists()
    )
    expired = and_(
        Task.state == "RUNNING",
        or_(
            TaskAttempt.lease_expires_at <= now,
            and_(TaskAttempt.id.is_(None), Task.updated_at <= cutoff),
        ),
    )
    query = (
        select(
            Task.id,
            Task.state,
            stage,
            LiveSession.id,
            PlatformAccount.platform,
            Task.updated_at,
            expired,
            Task.dispatch_generation,
        )
        .select_from(Task)
        .join(LiveSession, LiveSession.content_id == Task.content_id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(
            TaskAttempt, and_(TaskAttempt.task_id == Task.id, TaskAttempt.state == "RUNNING")
        )
        .where(
            Task.kind.in_(STAGE_SOURCE_KINDS),
            Task.control == "none",
            Task.state.not_in(TASK_TERMINAL_STATES),
            unknown_hold_clause().is_not(True),
            ~session_processing_blocked(),
            or_(
                expired,
                Task.state.in_(("WAITING_AUTH", "WAITING_BUDGET")),
                and_(
                    Task.state == "WAITING_DEPENDENCY",
                    Task.updated_at <= cutoff,
                    ~active_parent,
                ),
                and_(
                    Task.state.in_(("PENDING", "QUEUED", "RETRY_WAITING")),
                    Task.available_at <= cutoff,
                    Task.updated_at <= cutoff,
                    ~moving,
                ),
                and_(
                    Task.state == "RUNNING", Task.deadline_at <= cutoff, Task.updated_at <= cutoff
                ),
            ),
        )
        .order_by(Task.updated_at, Task.id)
    )
    signals: dict[str, Signal] = {}
    for task_id, state, kind, sid, platform, changed, lost, generation in await db.execute(query):
        if kind not in STAGE_LABELS:
            continue
        if lost:
            reason, title, body = (
                "PIPELINE_LEASE_EXPIRED",
                "执行租约失效",
                "任务未持有有效执行租约，请检查恢复进展。",
            )
        elif state in _WAITING:
            reason, title, body = _WAITING[state]
        else:
            reason, title, body = (
                "PIPELINE_TASK_STALLED",
                "任务未推进",
                "任务已到期且持续没有进展，请检查队列与执行记录。",
            )
        key = f"pipeline.task.{sid}.{kind}.{reason}"
        if key not in signals:
            signals[key] = Signal(
                key=key,
                reason=reason,
                severity="critical" if lost else "warning",
                title=f"{STAGE_LABELS[kind]}{title}",
                body=body,
                target="task",
                object_id=task_id,
                platform=platform,
                evidence=f"{task_id}:{generation}:{changed.isoformat()}",
            )
    return list(signals.values())


async def _still_missing(
    db: AsyncSession, stage: Stage, session: UUID, identity: str, item: dict[str, str]
) -> bool:
    """只对连续缺单的小集合二次核验，不在巡检中调用规划器或读取原始媒体。"""
    content = UUID(item["content"])
    if await authorized_session(db, content, stage) != session:
        return False
    matched = Task.idempotency_key == identity
    if "task" in item:
        matched = or_(matched, Task.id == UUID(item["task"]))
    if await db.scalar(select(Task.id).where(matched).limit(1)):
        return False
    if stage == "asr":
        artifact = UUID(item["artifact"])
        retained = (
            select(MediaSegment.id)
            .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
            .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
            .where(
                MediaSegment.artifact_id == artifact,
                MediaSegment.run_id == UUID(item["run"]),
                RecordingRun.session_id == session,
                MediaArtifact.released_at.is_(None),
                MediaArtifact.content_id == content,
                ~recording_files_retired(),
                ~select(MediaHold.id)
                .where(
                    MediaHold.artifact_id == artifact,
                    MediaHold.reason == "asr",
                    MediaHold.task_id.is_not(None),
                )
                .exists(),
                ~select(TranscriptSegment.id)
                .where(TranscriptSegment.artifact_id == artifact)
                .exists(),
            )
        )
        return bool(await db.scalar(retained.limit(1)))
    if stage == "correction":
        valid = (
            select(TranscriptSegment.id)
            .join(Document, Document.id == TranscriptSegment.raw_document_id)
            .where(
                TranscriptSegment.id == UUID(item["segment"]),
                TranscriptSegment.content_id == content,
                TranscriptSegment.corrected_document_id.is_(None),
                Document.state == "active",
                Document.current_version_id == UUID(item["raw"]),
            )
        )
        return bool(await db.scalar(valid))
    head = (
        select(DocumentVersion.id, DocumentVersion.origin, DocumentVersion.input_hash)
        .select_from(Document)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(Document.content_id == content)
    )
    if stage == "reading":
        head = head.where(Document.id == UUID(item["document"]))
    elif stage == "timeline":
        head = head.where(Document.kind == "timeline")
    else:
        if (
            await db.scalar(pending_archive(session))
            or await db.scalar(pending_audio(session))
            or await db.scalar(pending_text(content))
        ):
            return False
        head = head.join(Report, Report.document_id == Document.id).where(
            Report.kind == "live_transcript"
        )
    current = (await db.execute(head.limit(1))).first()
    if stage == "reading":
        return not current or (current.origin != "human" and current.input_hash != item["digest"])
    # 基准已变化时须由下一轮业务扫描重新确定输入，不能把上一版本延续至新一轮。
    return (not current or current.origin != "human") and (
        str(current.id) if current else ""
    ) == item["base"]


async def _scanner_signals(db: AsyncSession, now: datetime) -> list[Signal]:
    registry = await db.get(NoticeObservation, REGISTRY, populate_existing=True)
    if registry is None:
        # 从未启用标准处理的实例不能仅凭没有扫描记录判故障。
        if now - _STARTED < _GRACE or not await db.scalar(
            select(Setting.id).where(
                Setting.key == STANDARD_KEY, Setting.updated_at <= now - _GRACE
            )
        ):
            return []
        if not await db.scalar(
            select(or_(*(_eligible(stage).exists() for stage in STAGES.values())))
        ):
            return []
        return [
            Signal(
                key="pipeline.unobserved",
                reason="PIPELINE_UNOBSERVED",
                severity="warning",
                title="直播处理扫描状态未知",
                body="仍未收到主 Worker 的扫描登记，请检查处理服务。",
                target="system",
                evidence="unobserved",
            )
        ]
    data = registry.data
    started = datetime.fromisoformat(data["started"])
    signals = []
    for stage, period in data["periods"].items():
        last = datetime.fromisoformat(data["scans"][stage]) if stage in data["scans"] else started
        age = now - last
        if age >= _GRACE and age > timedelta(seconds=3 * period):
            signals.append(
                Signal(
                    key=f"pipeline.scan.{stage}",
                    reason="PIPELINE_SCAN_STALLED",
                    severity="critical",
                    title=f"{_NAMES[stage]}扫描中断",
                    body="主 Worker 未按期完成该阶段扫描，请检查处理服务和调度日志。",
                    target="system",
                    evidence=f"{data['worker']}:{last.isoformat()}",
                )
            )
    rows = await db.execute(
        select(NoticeObservation.key, NoticeObservation.data).where(
            NoticeObservation.key.like(SCOPE + "%"),
            NoticeObservation.data["worker"].astext == data["worker"],
        )
    )
    for key, observation in rows:
        _, _, name, sid = key.split(".", 3)
        if name not in data["periods"]:
            continue
        stage = cast(Stage, name)
        session = UUID(sid)
        for identity, item in observation["missing"].items():
            first = datetime.fromisoformat(item["first"])
            last = datetime.fromisoformat(item["last"])
            # 单次候选即使存放数小时也不升级，必须有真实的后续重复证据。
            if last - first < _GRACE or last > now:
                continue
            if await _still_missing(db, stage, session, identity, item):
                signals.append(
                    Signal(
                        key=f"pipeline.missing.{stage}.{sid}.{identity}",
                        reason="PIPELINE_TASK_MISSING",
                        severity="warning",
                        title=f"{_NAMES[stage]}任务未生成",
                        body="同一输入已连续多次通过调度检查，仍未找到对应任务或产物。",
                        target="live",
                        object_id=session,
                        evidence=item["first"],
                    )
                )
    return signals


async def pipeline_signals(db: AsyncSession, now: datetime) -> list[Signal]:
    """读取所有未解除信号。查询失败交由上层保留旧通知，禁止用空集合替代失败页。"""
    return [*await _billing(db, now), *await _tasks(db, now), *await _scanner_signals(db, now)]
