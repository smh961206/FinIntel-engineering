"""直播五阶段业务巡检。仅读取 Worker 扫描证据、业务任务、租约及费用预留。"""

from datetime import UTC, datetime, timedelta
from math import ceil
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement, Text, and_, case, func, or_, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.call_diagnostics import failure_label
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
from finintel.history import visible
from finintel.live_health import live_task_state, unknown_hold_clause
from finintel.live_policy import STAGES, STANDARD_KEY, Stage, _eligible, authorized_session
from finintel.notices import Signal
from finintel.pipeline_observation import REGISTRY, SCOPE, audio_identity
from finintel.recording.retirement import (
    dispatchable,
    recording_files_retired,
    session_processing_blocked,
)
from finintel.runtime.exception_receipts import archive_marker
from finintel.runtime.states import TASK_TERMINAL_STATES
from finintel.runtime.task_delivery import delivery_state
from finintel.task_stages import STAGE_LABELS, STAGE_SOURCE_KINDS, task_stage_expr
from finintel.timeline.closeout import pending_archive, pending_audio, pending_text

_GRACE = timedelta(seconds=90)
_STARTED = datetime.now(UTC)
_NAMES = {stage: STAGE_LABELS[kind] for kind, stage in STAGES.items()}


async def _billing(db: AsyncSession, now: datetime) -> list[Signal]:
    # 每个预留一行，不连接日月预算或把范围限于当前可见的场次、最近一次尝试。
    query = (
        select(UsageReservation.id, UsageReservation.state, Task.id, TaskAttempt.error)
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
    for reservation, state, task, error in await db.execute(query):
        label = failure_label(error)
        unknown = state == "unknown"
        signals.append(
            Signal(
                key=f"pipeline.billing.{reservation}",
                reason="BILLING_UNKNOWN" if unknown else "BILLING_UNSETTLED",
                severity="critical" if unknown else "warning",
                title="调用费用待对账" if unknown else "外部调用仍未结算",
                body=(label + "。 " if label else "")
                + (
                    "调用结果或费用尚未确认，请核对该笔预留与供应商账单。"
                    if unknown
                    else "调用已结束或执行租约已过期，费用仍在等待结算，请复核。"
                ),
                target="billing",
                object_id=task,
                evidence=f"{reservation}:{state}:{label}" if label else f"{reservation}:{state}",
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


# 默认调用上限（秒），为排队和执行各留一份，再加 60 秒收尾。
# 五阶段历史成功尝试均在 60 秒内。长调用使用本次运行实际冻结的更高上限。
_CALL_SECONDS: dict[Stage, int] = {
    "asr": 60,
    "correction": 45,
    "reading": 45,
    "timeline": 90,
    "summary": 180,
}


def running_grace(stage: Stage, timeout: int = 0) -> timedelta:
    return timedelta(seconds=2 * max(_CALL_SECONDS[stage], timeout) + 60)


async def _run_activity(db: AsyncSession, attempts: list[UUID]) -> dict[UUID, tuple[datetime, int]]:
    """只对超出常规时长的当前尝试批量补查执行边界，不读取提示词、响应和心跳。"""
    activity: dict[UUID, tuple[datetime, int]] = {}
    if not attempts:
        return activity
    query = select(
        AgentRun.task_attempt_id,
        AgentRun.created_at,
        AgentRun.finished_at,
        AgentRun.model_snapshot["timeout_seconds"],
    ).where(AgentRun.task_attempt_id.in_(attempts))
    for attempt, started, ended, raw in await db.execute(query):
        if attempt is None:
            continue
        observed, timeout = activity.get(attempt, (started, 0))
        if not ended and isinstance(raw, (int, float)) and 0 < raw <= 600:
            timeout = max(timeout, ceil(raw))
        activity[attempt] = max(observed, ended or started), timeout
    return activity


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
            # 只有真实推进或已核实交付才可暂缓积压提醒，未交付的旧部分结果不算。
            delivery_state(other).in_(("RUNNING", "SUCCESS")),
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
    running_since = func.coalesce(TaskAttempt.started_at, TaskAttempt.created_at)
    # 接回后旧录制的转写任务仍可保留，但不能继续提示它的处理积压。
    retired_audio = (
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == LiveSession.id,
            sql_cast(RecordingRun.id, Text)
            == Task.input_manifest["semantic_inputs"]["audio"]["run_id"].astext,
            recording_files_retired(),
        )
        .correlate(LiveSession, Task)
        .exists()
    )
    query = (
        select(
            Task.id,
            Task.state,
            stage,
            LiveSession.id,
            PlatformAccount.platform,
            Task.updated_at,
            expired.label("lost"),
            Task.dispatch_generation,
            TaskAttempt.id.label("attempt_id"),
            running_since.label("running_since"),
            Task.deadline_at,
            # 当前尝试启动、进度和工作流检查点是业务变化。单独 updated_at 不算进展。
            case(
                (
                    or_(Task.progress.is_not(None), Task.result_manifest["workflows"].is_not(None)),
                    Task.updated_at,
                )
            ).label("progress_at"),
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
            or_(Task.kind != "live_segment.asr", ~retired_audio),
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
                and_(
                    Task.state == "RUNNING",
                    Task.deadline_at.is_(None),
                    running_since <= now - min(map(running_grace, _CALL_SECONDS)),
                ),
            ),
        )
        .order_by(Task.updated_at, Task.id)
    )
    rows = (await db.execute(query)).all()
    activity = await _run_activity(
        db,
        [
            row.attempt_id
            for row in rows
            if row.attempt_id and row.deadline_at is None and not row.lost
        ],
    )
    signals: dict[str, Signal] = {}
    for row in rows:
        task_id, state, kind, sid, platform, changed, lost, generation = row[:8]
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
        elif state == "RUNNING" and row.deadline_at is None:
            start = row.running_since
            latest, timeout = activity.get(row.attempt_id, (start, 0))
            changed = max(start, latest, row.progress_at or start)
            if now - changed < running_grace(STAGES[kind], timeout):
                continue
            reason, title, body = (
                "PIPELINE_TASK_STALLED",
                "任务未推进",
                "执行租约仍有效，但长时间没有业务进展，请检查执行记录及服务状态。",
            )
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


async def _audio_signals(
    db: AsyncSession, session: UUID, failures: dict[str, dict[str, str]], now: datetime
) -> list[Signal]:
    """仅复核已连续失败的同版输入。复核完成由 Worker 报告，不能只看重启前的确认位。"""
    candidates = {
        UUID(item["run"]): (key, item["first"])
        for key, item in failures.items()
        if datetime.fromisoformat(item["first"]) + _GRACE
        <= datetime.fromisoformat(item["last"])
        <= now
    }
    if not candidates or not await db.scalar(_eligible("asr").where(LiveSession.id == session)):
        return []
    info = RecordingRun.process_info
    paused = (
        select(MediaSegment.id)
        .join(MediaHold, MediaHold.artifact_id == MediaSegment.artifact_id)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaSegment.run_id == RecordingRun.id,
            MediaHold.reason == "asr",
            MediaHold.released_at.is_(None),
            Task.kind == "live_segment.asr",
            Task.control.in_(("pause_requested", "paused")),
        )
        .correlate(RecordingRun)
        .exists()
    )
    query = select(RecordingRun.id, info["manifest_sha256"].astext).where(
        RecordingRun.id.in_(candidates.keys()),
        dispatchable((session,)),
        info["audio_batches"].as_integer() > 0,
        info["deferred_archive"].astext.is_(None),
        ~paused,
    )
    signals = []
    for run, digest in await db.execute(query):
        key, first = candidates[run]
        if audio_identity(run, digest) == key:
            signals.append(
                Signal(
                    key=f"pipeline.{key}",
                    reason="PIPELINE_AUDIO_INPUT_FAILED",
                    severity="warning",
                    title="转写音频读取失败",
                    body="多次无法读取或核验同一版录制清单或音频片段，请检查录制诊断和存储。",
                    target="live",
                    object_id=session,
                    evidence=first,
                )
            )
    return signals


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
    signals = []
    for stage, period in data["periods"].items():
        enabled = data.get("enabled", {}).get(stage, data["started"])
        last = datetime.fromisoformat(data["scans"].get(stage, enabled))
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
                    evidence=f"{period}:{last.isoformat()}",
                    continuous=True,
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
        if stage == "asr" and observation.get("audio"):
            signals.extend(await _audio_signals(db, session, observation["audio"], now))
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


async def _closeout(db: AsyncSession, now: datetime) -> list[Signal]:
    """最近七天的下播核验。先缩小到可见、已停止处理且有异常的场次。"""
    stage = task_stage_expr(Task)
    other = aliased(Task)
    outstanding = (
        select(other.id)
        .where(
            other.content_id == Task.content_id,
            task_stage_expr(other) == stage,
            other.state.not_in(TASK_TERMINAL_STATES),
        )
        .correlate(Task)
        .exists()
    )
    cutoff = now - timedelta(minutes=2)

    # 每场只核对最新的整场总结，避免旧版已切离产生假警报。
    def final_stage(t: type[Task]) -> ColumnElement[bool]:
        spec = t.input_manifest["semantic_inputs"]
        return and_(
            task_stage_expr(t) == "live.summary",
            t.state.in_(("SUCCESS", "PARTIAL_SUCCESS")),
            spec["code"].astext == "PT-010",
            spec["session_id"].astext == sql_cast(LiveSession.id, Text),
            spec["digest"].astext != "",
            or_(spec["summary_stage"].astext.is_(None), spec["summary_stage"].astext == "detail"),
            spec["page"].astext.is_(None),
            t.result_manifest["simulated"].astext.is_distinct_from("true"),
        )

    published = (
        select(Document.id)
        .join(Report, Report.document_id == Document.id)
        .where(
            Document.kind == "report",
            Document.content_id == Task.content_id,
            Document.state == "active",
            Report.kind == "live_transcript",
            Report.content_id == Task.content_id,
            Report.report_key == "transcript_final_v1:" + sql_cast(LiveSession.id, Text),
            sql_cast(Document.current_version_id, Text)
            == Task.result_manifest["result_version_ids"][0].astext,
        )
        .correlate(Task, LiveSession)
        .exists()
    )
    final = and_(
        final_stage(Task),
        ~published,
        ~select(other.id)
        .where(
            other.content_id == Task.content_id,
            task_stage_expr(other) == stage,
            other.created_at > Task.created_at,
            final_stage(other),
        )
        .correlate(Task, LiveSession)
        .exists(),
    )
    candidates = (
        await db.execute(
            select(
                Task.id,
                Task.content_id,
                LiveSession.id,
                PlatformAccount.platform,
                stage,
                Task.revision,
                Task.result_manifest["failure"],
            )
            .join_from(Task, LiveSession, LiveSession.content_id == Task.content_id)
            .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
            .where(
                LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
                LiveSession.ended_at.between(now - timedelta(days=7), cutoff),
                visible("live", LiveSession.id),
                ~session_processing_blocked(),
                visible("task", Task.id),
                Task.kind.in_(STAGE_SOURCE_KINDS),
                Task.updated_at <= cutoff,
                stage.in_(tuple(STAGE_LABELS)),
                or_(and_(Task.state == "FAILED", ~archive_marker()), final),
                ~outstanding,
            )
            .order_by(LiveSession.ended_at.desc(), Task.updated_at.desc(), Task.id)
        )
    ).all()
    if not candidates:
        return []
    states = dict(
        (
            await db.execute(
                select(
                    Task.id, live_task_state(list({r[1] for r in candidates if r[1] is not None}))
                ).where(Task.id.in_([r[0] for r in candidates]))
            )
        ).all()
    )
    signals: dict[str, Signal] = {}
    for key, _, sid, platform, kind, revision, failure in candidates:
        if states.get(key) not in ("FAILED", "PARTIAL_SUCCESS", "SUCCESS"):
            continue
        name = f"pipeline.closeout.{sid}.{kind}"
        if name not in signals:
            signals[name] = Signal(
                key=name,
                reason="PIPELINE_TASK_STALLED",
                severity="warning",
                title=f"{STAGE_LABELS[kind]}下播核验未通过",
                body=(failure_label(failure) + "。 " if failure_label(failure) else "")
                + "仍有失败或交付不完整的任务，请核对材料、任务和费用。巡检不会重发请求。",
                target="task",
                object_id=key,
                platform=platform,
                evidence=f"{key}:{revision}",
            )
    return list(signals.values())


async def pipeline_signals(db: AsyncSession, now: datetime) -> list[Signal]:
    """读取所有未解除信号。查询失败交由上层保留旧通知，禁止用空集合替代失败页。"""
    return [
        *await _billing(db, now),
        *await _tasks(db, now),
        *await _scanner_signals(db, now),
        *await _closeout(db, now),
    ]
