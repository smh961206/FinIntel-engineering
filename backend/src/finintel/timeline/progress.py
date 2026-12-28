"""按已登记媒体的区间核对逐字稿、分段来源、引用及任务进度。"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Text, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction
from sqlalchemy.orm import aliased

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaSegment,
    RecordingRun,
    Report,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    VersionCitation,
)
from finintel.history import visible
from finintel.live_health import RECONCILING, RECOVERED, live_task_state, unknown_hold_clause
from finintel.live_policy import authorized_session
from finintel.processing_results import ProcessingSnapshot, populate_results
from finintel.recording.audio_boundary import verified_audio_gaps
from finintel.task_stages import STAGE_LABELS, task_stage, task_stage_clause
from finintel.transcription.provenance import correction_source
from finintel.transcription.reading_query import current_layouts

from .closeout import pending_archive, pending_audio, pending_text
from .coverage import AUDIO_CLOCK_NOTE, _duration, _merge, _subtract, verified_empty_asr
from .summary_view import (
    LOCAL_ASSEMBLY_NOTE,
    LOCAL_CHAPTER_NOTE,
    LiveTranscriptSummary,
    published_summary,
)
from .transcript_final import WORKFLOW


class CoverageGap(BaseModel):
    start_ms: int
    end_ms: int


class LiveAnalysisProgress(BaseModel):
    audio_bps: int | None
    transcript_bps: int | None
    correction_bps: int | None
    correction_model_bps: int | None = None
    reading_bps: int | None = None
    reading_model_bps: int | None = None
    reading_deterministic_bps: int | None = None
    reading_fallback_bps: int | None = None
    timeline_bps: int | None
    summary_state: Literal[
        "NONE",
        "WAITING",
        "PROCESSING",
        "PARTIAL",
        "FAILED",
        "READY",
        "CANCELLED",
        "UNAVAILABLE",
    ] = "NONE"
    summary_wait_reason: (
        Literal[
            "LIVE",
            "ARCHIVE",
            "AUDIO",
            "TEXT",
            "DISPATCH",
            "QUEUE",
            "AUTH",
            "BUDGET",
            "RETRY",
            "DEPENDENCY",
            "RECONCILE",
            "RECOVERY",
            "CONTINUE",
        ]
        | None
    ) = None
    summary_idle_seconds: int | None = None
    summary_message: str = "本场尚无可读取的整场总结。"
    task_id: UUID | None = None
    audio_gaps: list[CoverageGap] = []
    audio_gap_count: int = 0
    transcript_gaps: list[CoverageGap] = []
    transcript_gap_count: int = 0
    empty_asr_ranges: list[CoverageGap] = []
    empty_asr_ms: int = 0
    correction_gaps: list[CoverageGap] = []
    correction_gap_count: int = 0
    timeline_gaps: list[CoverageGap] = []
    timeline_gap_count: int = 0


def _gap_view(
    source: list[tuple[int, int]], covered: list[tuple[int, int]]
) -> tuple[list[CoverageGap], int]:
    missing = _subtract(_merge(source), _merge(covered)) if source else []
    gaps = [CoverageGap(start_ms=start, end_ms=end) for start, end in missing]
    return gaps, len(missing)


_SUMMARY_ACTIVE_STATES = (
    "PENDING",
    "QUEUED",
    "RUNNING",
    "WAITING_AUTH",
    "WAITING_BUDGET",
    "RETRY_WAITING",
    "WAITING_DEPENDENCY",
)


def summary_status(view: LiveAnalysisProgress, state: str, reason: str | None) -> None:
    if state in ("RETRY_WAITING", "FAILED") and reason in (
        "unknown_external_side_effect",
        "UNKNOWN_EXTERNAL_EFFECT",
        "ANALYSIS_PRIOR_USAGE",
    ):
        view.summary_state = "FAILED" if state == "FAILED" else "WAITING"
        view.summary_wait_reason = "RECONCILE" if state != "FAILED" else None
        view.summary_message = "总结调用结果或费用待核对，确认前不会自动重发。"
    elif state in ("PENDING", "QUEUED"):
        view.summary_state = "WAITING"
        view.summary_wait_reason = "QUEUE"
        view.summary_message = (
            "总结任务已创建，等待执行。" if state == "PENDING" else "总结任务已入队，等待执行。"
        )
    elif state == "FAILED":
        view.summary_state = "FAILED"
        view.summary_message = {
            "SUMMARY_TRUNCATED": "总结输出达到上限，费用核实且可拆分时自动续算。",
            "ANALYSIS_FAILED": "模型分析失败，请查看任务记录并核对费用。",
            "PUBLICATION_FAILED": "总结发布失败，请核对输入版本和引用。",
            "INVALID_ANALYSIS": "输入或引用校验未通过，未发布总结。",
        }.get(reason or "", "总结处理失败，请查看任务记录。")
    elif state == "CANCELLED":
        view.summary_state = "CANCELLED"
        view.summary_message = "总结任务已取消。"
    elif state in ("WAITING_AUTH", "WAITING_BUDGET", "RETRY_WAITING", "WAITING_DEPENDENCY"):
        view.summary_state = "WAITING"
        if state == "WAITING_AUTH":
            view.summary_wait_reason = "AUTH"
        elif state == "WAITING_BUDGET":
            view.summary_wait_reason = "BUDGET"
        elif state == "RETRY_WAITING":
            view.summary_wait_reason = "RETRY"
        else:
            view.summary_wait_reason = "DEPENDENCY"
        view.summary_message = {
            "WAITING_AUTH": "等待服务授权。",
            "WAITING_BUDGET": "等待可用预算。",
            "RETRY_WAITING": "等待任务重试。",
        }.get(state, "等待前序任务完成。")
    else:
        view.summary_state = "PROCESSING"
        view.summary_message = "正在生成分章和整场总结…"


type SummaryRow = tuple[UUID, str, str | None, str | None]


@dataclass(frozen=True, slots=True)
class SummarySnapshot:
    """仅从同一详情请求的只读、一致性事务传入，不跨请求保存。"""

    session: UUID
    content: UUID
    transaction: AsyncSessionTransaction
    states: Mapping[UUID, tuple[int, str]]


async def _summary_task(
    db: AsyncSession,
    content: UUID,
    *,
    session: UUID | None = None,
    snapshot: SummarySnapshot | None = None,
) -> SummaryRow | None:
    """只读取整场总结阶段；最终时间轴沿用的 live.summary kind 不属于该状态。"""
    conditions = (
        Task.content_id == content,
        Task.kind.in_(("live.summary", "live.analysis")),
        task_stage_clause("live.summary"),
    )
    stage = case(
        (Task.result_manifest["result_version_ids"][0].astext.is_not(None), "published"),
        else_=Task.input_manifest["semantic_inputs"]["summary_stage"].astext,
    )
    query = select(Task.id, Task.state, Task.control_reason, stage).where(*conditions)
    order = (Task.created_at.desc(), Task.id.desc())
    # 并行的分章任务可能一成一败。只要还有活跃任务，就展示处理中；
    # 不按最新创建的那一条终态来回跳成失败或等待汇编。
    active = (
        await db.execute(
            query.where(Task.state.in_(_SUMMARY_ACTIVE_STATES), unknown_hold_clause().is_not(True))
            .order_by(*order)
            .limit(1)
        )
    ).first()
    if active:
        return active[0], active[1], active[2], active[3]

    async def resolve(rows: Iterable[SummaryRow]) -> SummaryRow | None:
        ordered = list(rows)
        selected = _terminal_summary(ordered)
        # 只有同场当前正式稿经正文、冻结输入和引用复验，才能优先于早期的对账提醒。
        if session and selected and selected[2] == "unknown_external_side_effect":
            for row in ordered:
                if row[1] == RECOVERED:
                    continue
                if (
                    row[1] == "SUCCESS"
                    and row[3] == "published"
                    and await _current_summary(db, session, content, row[0])
                ):
                    return row
                break
        return selected

    if (
        snapshot is not None
        and snapshot.session == session
        and snapshot.content == content
        and snapshot.transaction is db.get_transaction()
        and snapshot.transaction.is_active
    ):
        # 仍按数据库的创建顺序选择。只复用状态，阶段和报告归属均取本次查询。
        versions = list(
            await db.execute(
                select(Task.id, Task.revision, Task.control_reason, stage)
                .where(*conditions)
                .order_by(*order)
            )
        )
        known = snapshot.states
        if len(versions) == len(known) and all(
            key in known and known[key][0] == revision for key, revision, _, _ in versions
        ):
            return await resolve(
                (key, known[key][1], reason, step) for key, _, reason, step in versions
            )
    terminal = (
        select(Task.id, live_task_state([content]), Task.control_reason, stage)
        .where(*conditions)
        .order_by(*order)
    )
    return await resolve(
        (key, state, reason, step) for key, state, reason, step in await db.execute(terminal)
    )


def _terminal_summary(rows: Iterable[SummaryRow]) -> SummaryRow | None:
    # 老版整场任务会并行生成多页，后完成的一页不能替代其余失败或待对账页。
    latest = None
    failed = None
    for key, state, reason, step in rows:
        if state == RECONCILING:
            return key, "RETRY_WAITING", "unknown_external_side_effect", step
        if state == RECOVERED:
            continue
        if state == "PARTIAL_SUCCESS":
            state = "FAILED"
        if latest is None:
            latest = key, state, reason, step
        if state == "FAILED" and failed is None:
            failed = key, state, reason, step
    if latest and latest[1] == "SUCCESS" and latest[3] == "published":
        return latest
    return failed or latest


async def _current_summary(
    db: AsyncSession, session: UUID, content: UUID, task: UUID
) -> LiveTranscriptSummary | None:
    """同一版本取出正文与冻结覆盖，按报告页规则验收，省去分章等中间结果。"""
    payload = DocumentVersion.payload
    inputs = Task.input_manifest["semantic_inputs"]
    row = (
        await db.execute(
            select(payload["view"], payload["coverage"], payload["simulated"])
            .select_from(Document)
            .join(Report, Report.document_id == Document.id)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .join(Task, Task.id == task)
            .where(
                Report.report_key == f"{WORKFLOW}:{session}",
                Report.content_id == content,
                Report.kind == "live_transcript",
                DocumentVersion.document_id == Document.id,
                DocumentVersion.schema_version == WORKFLOW,
                DocumentVersion.origin == "ai",
                inputs["session_id"].astext == str(session),
                DocumentVersion.input_hash == inputs["digest"].astext,
                payload["task_id"].astext == str(task),
                payload["simulated"].astext == "false",
                Task.content_id == content,
                Task.result_manifest["result_version_ids"]
                == func.jsonb_build_array(cast(DocumentVersion.id, Text)),
                Document.content_id == content,
                Document.kind == "report",
                Document.state == "active",
            )
        )
    ).first()
    if not row:
        return None
    try:
        # 即使缺键也传入 NULL，不能把损坏的正式稿降级为通知用轻量投影。
        report = published_summary(
            {"task_id": str(task), "view": row[0], "coverage": row[1], "simulated": row[2]}
        )
    except ValueError:
        return None
    if report.session_id != session or report.content_id != content:
        return None
    return report


def _apply_summary_task(
    view: LiveAnalysisProgress,
    latest: tuple[UUID, str, str | None, str | None],
    report: LiveTranscriptSummary | None,
) -> None:
    view.task_id = latest[0]
    state = latest[1]
    # 交付只认本轮可读正式稿。材料缺口与本地补救均保留为诊断。
    if state in ("SUCCESS", "PARTIAL_SUCCESS") and report and report.task_id == view.task_id:
        view.summary_state = "READY"
        view.summary_message = "整场总结已生成。" + "".join(
            note for note in (LOCAL_CHAPTER_NOTE, LOCAL_ASSEMBLY_NOTE) if note in report.limitations
        )
    elif state in ("SUCCESS", "PARTIAL_SUCCESS") and latest[3] in ("published", "regenerate"):
        view.summary_state = "UNAVAILABLE"
        view.summary_message = "本轮总结发布版本不可用，请核对任务结果和报告引用。"
    elif state in ("SUCCESS", "PARTIAL_SUCCESS"):
        # 历史逐页任务和分阶段任务在两次调度之间只表示本步已完成。
        view.summary_state = "WAITING"
        view.summary_wait_reason = "CONTINUE"
        view.summary_message = {
            "chapters": "分章结果已保存，等待调度后续分章或综述。",
            "overview": "综述与补充已保存，等待调度详述与发布。",
            "detail": "详述结果已保存，等待后续详述与发布。",
        }.get(latest[3] or "", "分章结果已保存，正在等待整场汇编与发布。")
    else:
        summary_status(view, state, latest[2])
        if state == "RUNNING":
            view.summary_message = {
                "chapters": "正在整理分章。",
                "overview": "正在生成综述与补充。",
                "detail": "正在生成详述并汇编发布。",
            }.get(latest[3] or "", view.summary_message)


async def closeout_wait(
    db: AsyncSession, session: UUID, content: UUID, view: LiveAnalysisProgress
) -> None:
    live = await db.get(LiveSession, session)
    if not live or not live.ended_at:
        return
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    waiting_kinds = (
        "live_segment.asr",
        "live_segment.correct",
        "transcript.reading_layout",
        "live.analysis",
        "live.summary",
    )
    blocked = (
        await db.execute(
            select(Task.id, Task.kind, Task.control_reason, Task.input_manifest)
            .where(
                Task.content_id == content,
                Task.kind.in_(waiting_kinds),
                (Task.state == "RUNNING")
                & select(TaskAttempt.id)
                .where(
                    TaskAttempt.task_id == Task.id,
                    TaskAttempt.state == "RUNNING",
                    TaskAttempt.lease_expires_at <= now,
                )
                .exists(),
            )
            .order_by(Task.created_at)
            .limit(1)
        )
    ).first()
    if blocked:
        view.task_id = blocked[0]
        view.summary_state = "WAITING"
        stage = task_stage(blocked[1], blocked[3])
        label = (
            "历史时间轴"
            if stage == "legacy.final_timeline"
            else STAGE_LABELS.get(stage, blocked[1])
        )
        view.summary_wait_reason = "RECOVERY"
        view.summary_message = label + "任务租约已过期，正在等待恢复检查。"
    elif await db.scalar(pending_archive(session)):
        view.summary_state = "WAITING"
        view.summary_wait_reason = "ARCHIVE"
        view.summary_message = "尾片仍在核验封存，完成后再生成整场总结。"
    elif await db.scalar(pending_audio(session)):
        view.summary_state = "WAITING"
        view.summary_wait_reason = "AUDIO"
        view.summary_message = "关场后音频仍在登记或核验，完成后再生成整场总结。"
    elif not view.task_id:
        if await db.scalar(pending_text(content)):
            view.summary_wait_reason = "TEXT"
            view.summary_message = "正在等待直播转写、逐字稿校对和语义分段收尾。"
        elif view.transcript_bps in (None, 0):
            # 所有自动文字任务都已结束却没有可用正文。不能反复用“等待收尾”
            # 掩盖输入缺失，也不自动追加第三次付费识别。
            view.summary_state = "UNAVAILABLE"
            view.summary_wait_reason = None
            view.summary_message = (
                "已登记的音频未形成可用逐字稿，因此未生成整场总结。"
                "请查看转写任务与录制诊断，核对空识别、执行异常或覆盖缺口。"
            )
        else:
            view.summary_wait_reason = "DISPATCH"
            view.summary_message = "关场文字处理已结束，已有可用逐字稿，等待调度创建整场总结任务。"


async def read_progress(
    db: AsyncSession,
    session: UUID,
    content: UUID,
    *,
    snapshot: SummarySnapshot | None = None,
    processing: ProcessingSnapshot | None = None,
    media_only: bool = False,
) -> LiveAnalysisProgress:
    timeline = select(Document.current_version_id).where(
        Document.content_id == content, Document.kind == "timeline", Document.state == "active"
    )
    cited = select(VersionCitation.anchor_id).where(VersionCitation.version_id.in_(timeline))
    s = TranscriptSegment
    corrected_doc, corrected_version = aliased(Document), aliased(DocumentVersion)
    # 只对当前空原稿读取结算证据。正常文字行不加载模型响应。
    empty_source = (
        (Document.content_id == content)
        & (Document.kind == "raw_asr")
        & (DocumentVersion.document_id == Document.id)
        & (DocumentVersion.origin == "source")
        & (func.btrim(DocumentVersion.body) == "")
        & (s.part_no == 1)
        & (SourceAnchor.part_no == s.part_no)
        & (SourceAnchor.precision == s.precision)
        & (SourceAnchor.artifact_id == MediaSegment.artifact_id)
        & (SourceAnchor.start_ms == MediaSegment.start_ms)
        & (SourceAnchor.end_ms == MediaSegment.end_ms)
        & (SourceAnchor.quote_text == DocumentVersion.body)
    )
    q = (
        select(
            MediaSegment.start_ms,
            MediaSegment.end_ms,
            MediaSegment.track,
            s.id,
            corrected_version.id,
            DocumentVersion.body,
            SourceAnchor.id.in_(cited),
            DocumentVersion.id,
            correction_source(corrected_version, corrected_doc),
            case((empty_source, DocumentVersion.payload)).label("empty_payload"),
            AgentRun.state.label("asr_state"),
        )
        .select_from(MediaSegment)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .outerjoin(
            s,
            (s.artifact_id == MediaSegment.artifact_id)
            & (s.content_id == content)
            & (s.start_ms == MediaSegment.start_ms)
            & (s.end_ms == MediaSegment.end_ms),
        )
        .outerjoin(Document, Document.id == s.raw_document_id)
        .outerjoin(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .outerjoin(
            AgentRun,
            (AgentRun.id == DocumentVersion.agent_run_id)
            & (func.btrim(DocumentVersion.body) == ""),
        )
        .outerjoin(
            corrected_doc,
            (corrected_doc.id == s.corrected_document_id)
            & (corrected_doc.content_id == content)
            & (corrected_doc.kind == "transcript")
            & (corrected_doc.state == "active"),
        )
        .outerjoin(
            corrected_version,
            corrected_version.id == corrected_doc.current_version_id,
        )
        .outerjoin(
            SourceAnchor,
            (SourceAnchor.source_version_id == Document.current_version_id)
            & (SourceAnchor.media_segment_id == MediaSegment.id),
        )
        .where(RecordingRun.session_id == session)
    )
    tracks: list[list[tuple[int, int]]] = [[], [], [], []]
    empty: list[tuple[int, int]] = []
    model_corrections: list[tuple[int, int]] = []
    reading: dict[str, list[tuple[int, int]]] = {
        "model": [],
        "deterministic": [],
        "settled_fallback": [],
    }
    rows = list(await db.execute(q))
    layouts = await current_layouts(db, content) if any(row[3] for row in rows) else {}
    duration = 0
    for start, end, track, line_id, corrected, raw_text, topic, raw, source, payload, state in rows:
        duration = max(duration, end)
        if track == "audio" and 0 <= start < end:
            recognized = isinstance(raw_text, str) and bool(raw_text.strip())
            if not recognized and corrected is None and verified_empty_asr(payload, state):
                empty.append((start, end))
            for spans, include in zip(
                tracks, (True, recognized, corrected is not None, topic), strict=True
            ):
                if include:
                    spans.append((start, end))
            if recognized and source == "model":
                model_corrections.append((start, end))
            entry = layouts.get(line_id)
            if entry and recognized:
                line, breaks = entry
                if (
                    line.raw_version_id == raw
                    and line.corrected_version_id == corrected
                    and (line.start_ms, line.end_ms) == (start, end)
                    and breaks.source in reading
                ):
                    reading[breaks.source].append((start, end))

    def coverage(spans: list[tuple[int, int]]) -> int | None:
        return _duration(_merge(spans)) * 10000 // duration if duration else None

    audio, transcript, correction, topics = map(coverage, tracks)
    audio_gaps, audio_gap_count = _gap_view([(0, duration)] if duration else [], tracks[0])
    # 仅完整差集核验通过时移除表观缺口。覆盖率仍按原登记区间计算。
    clock_verified = bool(audio_gaps) and await verified_audio_gaps(
        db, session, [(gap.start_ms, gap.end_ms) for gap in audio_gaps], duration
    )
    if clock_verified:
        audio_gaps, audio_gap_count = [], 0
    empty = _subtract(_merge(empty), _merge(tracks[1]))
    transcript_gaps, transcript_gap_count = _gap_view(tracks[0], tracks[1] + empty)
    correction_gaps, correction_gap_count = _gap_view(tracks[1], tracks[2])
    timeline_gaps, timeline_gap_count = _gap_view(tracks[2], tracks[3])
    view = LiveAnalysisProgress(
        audio_bps=audio,
        transcript_bps=transcript,
        correction_bps=correction,
        correction_model_bps=coverage(model_corrections),
        reading_bps=coverage([span for group in reading.values() for span in group]),
        reading_model_bps=coverage(reading["model"]),
        reading_deterministic_bps=coverage(reading["deterministic"]),
        reading_fallback_bps=coverage(reading["settled_fallback"]),
        timeline_bps=topics,
        audio_gaps=audio_gaps,
        audio_gap_count=audio_gap_count,
        transcript_gaps=transcript_gaps,
        transcript_gap_count=transcript_gap_count,
        empty_asr_ranges=[CoverageGap(start_ms=a, end_ms=b) for a, b in empty],
        empty_asr_ms=_duration(empty),
        correction_gaps=correction_gaps,
        correction_gap_count=correction_gap_count,
        timeline_gaps=timeline_gaps,
        timeline_gap_count=timeline_gap_count,
    )
    if processing is not None:
        await populate_results(
            db,
            session,
            content,
            processing,
            duration,
            layouts,
            empty,
            _duration(_merge(tracks[0])),
            clock_verified,
        )
    if media_only:
        return view
    latest = await _summary_task(db, content, session=session, snapshot=snapshot)
    if latest:
        report = (
            await _current_summary(db, session, content, latest[0])
            if latest[1] in ("SUCCESS", "PARTIAL_SUCCESS")
            else None
        )
        _apply_summary_task(view, latest, report)
    elif await authorized_session(db, content, "summary") == session:
        view.summary_state = "WAITING"
        view.summary_wait_reason = "LIVE"
        view.summary_message = "下播后，尾片封存和逐字稿处理完成时自动生成。"
    if clock_verified and view.summary_state == "READY":
        view.summary_message += AUDIO_CLOCK_NOTE
    if view.summary_state in ("WAITING", "PROCESSING") and view.summary_wait_reason != "RECONCILE":
        await closeout_wait(db, session, content, view)
        if view.summary_wait_reason in ("DISPATCH", "CONTINUE", "QUEUE"):
            target = (
                Task.id == view.task_id
                if view.task_id
                else Task.kind.in_(
                    ("live_segment.asr", "live_segment.correct", "transcript.reading_layout")
                )
            )
            age = await db.scalar(
                select(
                    func.extract("epoch", func.clock_timestamp() - func.max(Task.updated_at))
                ).where(Task.content_id == content, target)
            )
            if age is not None:
                view.summary_idle_seconds = max(0, int(age))
    # 任务仍是进度、报告归属和等待时长的依据。仅在最终投影时裁掉不可用的入口，
    # 包括 closeout_wait 选择的上游恢复任务，不回退到较旧的可见任务。
    if view.task_id is not None and not await db.scalar(
        select(Task.id).where(
            Task.id == view.task_id, Task.content_id == content, visible("task", Task.id)
        )
    ):
        view.task_id = None
    return view
