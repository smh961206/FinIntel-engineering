"""下播只读验收。以同一快照核对当前登记、正式发布、补片及本地费用证据。"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaHold,
    MediaSegment,
    RecordingGap,
    RecordingRun,
    Task,
    TaskAttempt,
    ToolCall,
    UsageLedger,
    UsageReservation,
)
from finintel.db.models import Report as PublishedReport
from finintel.live_health import StageHealth, stage_overview
from finintel.summary_phases import LOCAL_ASSEMBLY_NOTE, LOCAL_CHAPTER_NOTE
from finintel.timeline.audio_gaps import audio_gaps
from finintel.timeline.closeout import pending_archive, pending_audio, pending_text
from finintel.timeline.coverage import Span, _duration, _merge, _subtract
from finintel.timeline.progress import SummarySnapshot, _current_summary, read_progress
from finintel.timeline.transcript_final import WORKFLOW

from .audio_status import audio_dispatch_confirmed
from .envelope_store import retention_review
from .media_discontinuity import MEDIA_DISCONTINUITY
from .quality import _elapsed, summarize

type Report = dict[str, Any]


def reason(code: str) -> str:
    # 诊断只保留已知原因码，不输出异常原文或平台返回值。
    return (
        code
        if code
        in {
            "MEDIA_GAP",
            "MEDIA_DISCONTINUITY",
            "DISCONNECT",
            "CAPTURE_PAUSE",
            "TAIL_UNVERIFIED",
            "AUDIO_MISSING",
            "ASR_MISSING",
            "CORRECTION_MISSING",
            "RECONNECT",
            "MANUAL_STOP",
            "NO_COMMON_EDGE",
            "PROBE_TIMEOUT",
            "MISSING_TRACK",
            "RECORDING_GAP",
        }
        else "OTHER"
    )


def conclusion(health: list[StageHealth], kind: str, missing: int, has_input: bool) -> str:
    stage = next((s for s in health if s.kind == kind), None)
    if not has_input:
        return "没有可核验输入"
    if stage is None:
        return "缺少任务证据"
    if stage.reconciling:
        return "费用待对账"
    if stage.pending or stage.running:
        return "处理中"
    if stage.unrecovered_failures or stage.state != "SUCCESS":
        return "任务待复核"
    return "材料未覆盖" if missing else "已完成"


def ranges(spans: Iterable[Span]) -> Report:
    merged = _merge(spans)
    return {"区间数": len(merged), "毫秒": _duration(merged), "前十段": merged[:10]}


def tracks(video: list[Span], audio: list[Span]) -> Report:
    v, a = _merge(video), _merge(audio)
    return {
        "录像终点": v[-1][1] if v else None,
        "音频终点": a[-1][1] if a else None,
        "录像覆盖": _duration(v) if v else None,
        "音频覆盖": _duration(a) if a else None,
        "录像有音频未登记": ranges(_subtract(v, a)),
        "音频有录像未登记": ranges(_subtract(a, v)),
    }


# 同一预留可含多行调整。只把跨预留的相同请求、重复计费的同片列为待查。
type FeeRow = tuple[UUID, str, str | None, str | None, bool | None, str | None]


def billing(rows: Iterable[FeeRow]) -> Report:
    states: dict[UUID, str] = {}
    requests: dict[tuple[str, str], set[UUID]] = defaultdict(set)
    artifacts: dict[str, set[UUID]] = defaultdict(set)
    ledger: set[UUID] = set()
    unidentified: set[UUID] = set()
    for rid, state, provider, request, charged, artifact in rows:
        states[rid] = state
        if provider is None:
            continue
        ledger.add(rid)
        if not charged:
            continue
        if request and request.strip():
            requests[(provider, request)].add(rid)
        else:
            unidentified.add(rid)
        if artifact:
            artifacts[artifact].add(rid)
    missing = sum(s == "settled" and k not in ledger for k, s in states.items())
    duplicate = sum(len(ids) > 1 for ids in requests.values())
    repeated = sum(len(ids) > 1 for ids in artifacts.values())
    pending = sum(s not in ("settled", "released") for s in states.values())
    if duplicate or repeated:
        status = "疑似重复需复核"
    elif pending or missing:
        status = "待对账"
    elif unidentified or not requests:
        status = "证据不足"
    else:
        status = "本地未见重复"
    return {
        "预留状态": dict(Counter(states.values())),
        "未结": pending,
        "已结无账本": missing,
        "正扣费缺请求号": len(unidentified),
        "同请求跨预留": duplicate,
        "同音频多笔扣费": repeated,
        "结论": status,
    }


async def _fees(db: AsyncSession, content: UUID) -> Report:
    r, ledger = UsageReservation, UsageLedger
    q = (
        select(
            r.id,
            r.state,
            ledger.provider,
            ledger.provider_request_id,
            ledger.budget_amount > 0,
            case(
                (
                    Task.kind == "live_segment.asr",
                    Task.input_manifest["semantic_inputs"]["artifact_id"].astext,
                )
            ),
        )
        .select_from(r)
        .outerjoin(ToolCall, ToolCall.id == r.tool_call_id)
        .join(AgentRun, AgentRun.id == func.coalesce(r.agent_run_id, ToolCall.agent_run_id))
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .outerjoin(ledger, ledger.reservation_id == r.id)
        .where(Task.content_id == content)
    )
    return billing(tuple(row) for row in await db.execute(q))


async def _media(db: AsyncSession, live: LiveSession) -> Report:
    runs = list(
        await db.scalars(
            select(RecordingRun)
            .where(RecordingRun.session_id == live.id)
            .order_by(RecordingRun.run_no)
        )
    )
    jobs = (
        select(MediaHold.artifact_id, func.count(func.distinct(Task.id)).label("n"))
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            Task.content_id == live.content_id,
            MediaHold.reason == "asr",
            Task.kind == "live_segment.asr",
        )
        .group_by(MediaHold.artifact_id)
        .subquery()
    )
    m = MediaSegment
    q = (
        select(m.run_id, m.track, m.start_ms, m.end_ms, m.source_pts["speech"]["archive"], jobs.c.n)
        .outerjoin(jobs, jobs.c.artifact_id == m.artifact_id)
        .where(m.run_id.in_([r.id for r in runs]))
        .order_by(m.start_ms, m.id)
    )
    video: list[Span] = []
    audio: list[Span] = []
    patches: dict[UUID, list[tuple[int, int, object, int]]] = defaultdict(list)
    unregistered: list[Span] = []
    multi = 0
    for rid, track, start, end, archive, n in await db.execute(q):
        if track == "video":
            video.append((start, end))
            continue
        audio.append((start, end))
        if not n:
            unregistered.append((start, end))
        elif n > 1:
            multi += 1
        if archive is not None:
            patches[rid].append((start, end, archive, n or 0))
    reviews = []
    for run in runs:
        info = run.process_info
        review = info.get("audio_review_v1") or {}
        confirmed = audio_dispatch_confirmed(info)
        status = review.get("state") if confirmed else "待复核"
        if "audio_review_v1" not in info:
            status = "无新版记录"
        clips = patches[run.id]
        added = None
        if status == "APPENDED":
            if len(clips) == 1:
                start, end, source, count = clips[0]
                if (
                    source == review.get("archive")
                    and end == review.get("audio_end_ms")
                    and isinstance(source, dict)
                    and source.get("manifest") == info.get("manifest_sha256")
                    and count == 1
                ):
                    added = end - start
            if added is None:
                status = "补片凭据不一致"
        reviews.append(
            {
                "运行": run.run_no,
                "录制状态": run.state,
                "已恢复独立录像": bool(info.get("independent_video_recovery")),
                "状态": status,
                "未核原因": reason(review.get("reason", "")) if status == "UNVERIFIED" else None,
                "补片数": len(clips),
                "核实补片毫秒": added,
                "跳过批次": len(info.get("audio_unverified_batches") or []),
            }
        )
    gaps = list(
        await db.execute(
            select(
                RecordingGap.start_ms,
                RecordingGap.end_ms,
                RecordingGap.reason,
                RecordingGap.precision,
            )
            .where(RecordingGap.session_id == live.id)
            .order_by(RecordingGap.start_ms, RecordingGap.id)
        )
    )
    # 与录制详情共用双轨核验和首份媒体计时，登记差集和双轨缺口不能相加。
    quality = summarize(
        live.detected_at,
        (run.process_info for run in runs),
        (
            (a, b)
            for a, b, code, precision in gaps
            if code == MEDIA_DISCONTINUITY and precision == "PTS" and b is not None
        ),
    )
    # 与冻结逐字稿共用投影。原录像边界仍单列，不能把两组区间相加。
    projected = sorted(await audio_gaps(db, live.id), key=lambda g: (g.start_ms, g.id))
    tail = bool(
        runs
        and (
            runs[-1].state in ("INTERRUPTED", "FAILED")
            or runs[-1].process_info.get("tail_unverified")
        )
    )
    return {
        **tracks(video, audio),
        "副本保护": await retention_review(db, live, runs, has_gaps=bool(gaps)),
        "开播到发现": _elapsed(live.started_at, live.detected_at),
        "发现到首份媒体": quality.first_media_ms if quality else None,
        "双轨已证实缺口": quality.verified_gap_ms
        if quality and (quality.verified_gap_count or not quality.incomplete)
        else None,
        "双轨核验完整": bool(quality and not quality.incomplete and video),
        "末尾未证实": tail or any(g[1] is None for g in gaps) or not runs,
        "录制缺口数": len(gaps),
        "音频受影响的录制缺口数": len(projected),
        "前十处音频投影": [(g.start_ms, g.end_ms, reason(g.reason)) for g in projected[:10]],
        "前十处录制缺口": [(a, b, reason(code)) for a, b, code, _ in gaps[:10]],
        "未建转写任务": ranges(unregistered),
        "多任务音频片数": multi,
        "各轮核验": reviews,
    }


async def publication_times(db: AsyncSession, live: LiveSession, task: UUID) -> Report:
    """仅在本轮正式稿已经核实可读后采集落库时间。首版和当前修订分别计时。"""
    d, v, r = Document, DocumentVersion, PublishedReport
    rows = await db.execute(
        select(v.revision, v.created_at, d.current_version_id == v.id)
        .select_from(r)
        .join(d, d.id == r.document_id)
        .join(v, v.document_id == d.id)
        .where(
            r.report_key == f"{WORKFLOW}:{live.id}",
            r.kind == "live_transcript",
            r.content_id == live.content_id,
            d.content_id == live.content_id,
            d.state == "active",
            d.kind == "report",
            v.origin == "ai",
            v.schema_version == WORKFLOW,
            v.payload["simulated"].astext == "false",
            v.payload["view"]["session_id"].astext == str(live.id),
            v.payload["view"]["content_id"].astext == str(live.content_id),
            (v.revision == 1) | (v.id == d.current_version_id),
            (v.id != d.current_version_id) | (v.payload["task_id"].astext == str(task)),
        )
    )
    first = current = revision = None
    for number, stamp, active in rows:
        if number == 1:
            first = _elapsed(live.ended_at, stamp)
        if active:
            current = _elapsed(live.ended_at, stamp)
            revision = number
    return {
        "首版落库毫秒": first if revision else None,
        "当前版落库毫秒": current,
        "当前版次": revision,
    }


async def inspect_session(db: AsyncSession, live: LiveSession, platform: str) -> Report:
    """调用方提供只读快照。不查文件，不创建或推进任务。"""
    sid, cid = live.id, live.content_id
    states: dict[UUID, tuple[int, str]] = {}
    health, tasks = await stage_overview(db, cid, summary_states=states)
    tx = db.get_transaction()
    assert tx is not None
    progress = await read_progress(db, sid, cid, snapshot=SummarySnapshot(sid, cid, tx, states))
    frozen = None
    if progress.summary_state == "READY" and progress.task_id:
        summary = await _current_summary(db, sid, cid, progress.task_id)
        if summary:
            frozen = {
                **await publication_times(db, live, progress.task_id),
                "本地摘录": LOCAL_CHAPTER_NOTE in summary.limitations,
                "本地汇编": LOCAL_ASSEMBLY_NOTE in summary.limitations,
                "引用数": len(summary.citations),
                "缺口数": len(summary.gaps),
                "前十处": [(g.start_ms, g.end_ms, reason(g.reason)) for g in summary.gaps[:10]],
            }
    media = await _media(db, live)
    pending = {
        "封存": bool(await db.scalar(pending_archive(sid))),
        "音频": bool(await db.scalar(pending_audio(sid))),
        "文字": bool(await db.scalar(pending_text(cid))),
    }
    asr = conclusion(
        health, "live_segment.asr", progress.transcript_gap_count, bool(media["音频覆盖"])
    )
    correction = conclusion(
        health,
        "live_segment.correct",
        progress.correction_gap_count,
        bool(progress.transcript_bps) or any(h.kind == "live_segment.correct" for h in health),
    )
    if asr == "已完成" and (pending["封存"] or pending["音频"] or media["未建转写任务"]["区间数"]):
        asr = "等待音频登记"
    return {
        "转写": asr,
        "校对": correction,
        "场次": sid.hex[:12],
        "平台": platform,
        "发现": live.detected_at.isoformat(),
        "下播": live.ended_at.isoformat() if live.ended_at else None,
        "场次状态": live.state,
        "副本保护": media.pop("副本保护"),
        "登记毫秒": media,
        "待处理": pending,
        "当前材料": {
            "音频缺口": ranges((g.start_ms, g.end_ms) for g in progress.audio_gaps),
            "未识别": ranges((g.start_ms, g.end_ms) for g in progress.transcript_gaps),
            "已核空识别毫秒": progress.empty_asr_ms,
            "未校对": ranges((g.start_ms, g.end_ms) for g in progress.correction_gaps),
        },
        "任务状态计数": {
            kind: dict(Counter(state for stage, state, _ in tasks if stage == kind))
            for kind in sorted({stage for stage, _, _ in tasks})
        },
        "任务": {
            h.kind: {
                "状态": h.state,
                "在途": h.pending + h.running,
                "重试次数": h.retries,
                "已恢复失败": h.failures - h.unrecovered_failures,
                "未恢复失败": h.unrecovered_failures,
                "待对账": h.reconciling,
            }
            for h in health
        },
        "整场总结": {
            "状态": progress.summary_state,
            "等待": progress.summary_wait_reason,
            "本轮可读": frozen is not None,
            "冻结材料": frozen,
        },
        "本地费用": await _fees(db, cid),
    }
