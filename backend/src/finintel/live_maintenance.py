"""Worker 的独立维护循环。每条链路单独分页，不在任务间共享事务。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.providers import ProviderRegistry
from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import LiveSession, RecordingRun, TranscriptSegment
from finintel.db.notifications import SUMMARY_TRANSITION_CHANNEL
from finintel.heartbeat import count_activity, measure_activity
from finintel.live_policy import Stage, authorized_session, eligible_page
from finintel.pipeline_observation import PipelineObserver, ScanPage
from finintel.quality_batch import CONTENT_BY_SESSION, batch_open
from finintel.recording.audio_status import confirmed_audio_clause
from finintel.recording.reconcile import reconcile_page
from finintel.recording.recovery import recover_page
from finintel.recording.retirement import dispatchable
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import TaskRuntime
from finintel.timeline import Batch
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.report_index import index_page
from finintel.timeline.schedule import schedule_page
from finintel.timeline.trigger import scan_revisions
from finintel.transcription.candidates import load_seed
from finintel.transcription.entity import EntitySample, scan_entities
from finintel.transcription.holds import release_terminal_holds
from finintel.transcription.pilot import bind_text_pilot, resolve_next_live
from finintel.transcription.reading_layout_jobs import audio_drained, scan_reading_layouts
from finintel.transcription.real_correction import scan_real_correction
from finintel.transcription.schedule import CorrectionSample, scan_corrections

logger = logging.getLogger(__name__)
type Page = Callable[[UUID | None], Awaitable[UUID | None]]
type CountedPage = Callable[[UUID | None], Awaitable[tuple[int, UUID | None]]]

# 每个新阶段都要明确响应时限，不能隐式加入每秒扫描。
SCAN_SECONDS = {
    "recording": 1,
    "audio": 1,
    "real-correction": 1,
    "correction": 1,
    "holds": 5,
    "index": 5,
    "reports": 5,
    "entities": 5,
    "timeline": 5,
    "expired-leases": 5,
    "reading-layout": 10,
    "topics": 15,
    "summary": 30,
}


async def _poll(
    name: str,
    scan: Page | CountedPage,
    *,
    interval: float,
    wake: asyncio.Event | None = None,
) -> None:
    cursor = None
    while True:
        if wake is not None:
            wake.clear()
        delay = interval
        try:
            with measure_activity(f"scan.{name}"):
                page = await scan(cursor)
                if isinstance(page, tuple):
                    released, cursor = page
                    count_activity(f"scan.{name}.released", released)
                    if released and cursor:
                        delay = 1
                else:
                    cursor = page
                    if cursor and name in ("index", "reports"):
                        delay = 1
        except Exception as exc:
            # 对外仅记录异常类型，避免 SQL 参数、内容或本地路径进入日志。
            logger.warning("直播维护失败 stage=%s error=%s", name, type(exc).__name__)
        if wake is None:
            await asyncio.sleep(delay)
            continue
        with suppress(TimeoutError):
            await asyncio.wait_for(wake.wait(), timeout=delay)
            count_activity(f"scan.{name}.signals")


class SummaryWake(asyncio.Event):
    """同场合并，溢出或旧版空通知由常规扫描接管。"""

    def __init__(self) -> None:
        super().__init__()
        self.pending: dict[UUID, None] = {}

        self.downstream: dict[str, tuple[SummaryWake, ...]] = {}

    def receive(self, payload: str) -> None:
        kind, _, raw = payload.rpartition(":")
        if not raw:
            self.set()
            return
        try:
            content = UUID(raw)
        except ValueError:
            return
        for wake in (*self.downstream.get(kind, ()), self):
            if len(wake.pending) < 512:
                wake.pending[content] = None
            wake.set()


async def listen_summary_transitions(dsn: str, wake: asyncio.Event) -> None:
    """监听已提交的总结节点终态；断线期间由 30 秒兜底扫描保证继续推进。"""
    retry_seconds = 1.0
    while True:
        try:
            async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
                await connection.execute(f"LISTEN {SUMMARY_TRANSITION_CHANNEL}")
                retry_seconds = 1.0
                async for notification in connection.notifies():
                    if isinstance(wake, SummaryWake):
                        wake.receive(notification.payload)
                    else:
                        wake.set()
            raise ConnectionError("summary notification stream closed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("总结接续通知不可用 error=%s", type(exc).__name__)
            await asyncio.sleep(retry_seconds)
            retry_seconds = min(30.0, retry_seconds * 2)


# 沉寂的历史场次仍扫全量，只在整轮完成后短暂等待。判断结果不能作为授权。
HISTORY_SECONDS = 5.0
_RECENT_WORK = select(
    or_(
        select(LiveSession.id)
        .where(
            or_(
                LiveSession.ended_at.is_(None),
                LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
                LiveSession.ended_at >= func.now() - timedelta(minutes=5),
            )
        )
        .exists(),
        select(RecordingRun.id).where(RecordingRun.ended_at.is_(None)).exists(),
    )
)


async def _empty_sessions(
    db: AsyncSession, stage: Stage, sessions: list[UUID], completed: dict[UUID, str]
) -> set[UUID]:
    """只排除已证明本页无需处理的场次。未结束、疑似缺失或清单变更仍逐场核验。"""
    if not sessions:
        return set()
    if stage == "correction":
        need = (
            select(TranscriptSegment.id)
            .where(
                TranscriptSegment.content_id == LiveSession.content_id,
                TranscriptSegment.corrected_document_id.is_(None),
            )
            .exists()
        )
        return set(
            await db.scalars(
                select(LiveSession.id).where(
                    LiveSession.id.in_(sessions), LiveSession.ended_at.is_not(None), ~need
                )
            )
        )
    if stage != "asr":
        return set()
    # 不调用带空元组的 dispatchable，空元组代表合成流。
    info = RecordingRun.process_info
    runs = await db.execute(
        select(
            RecordingRun.session_id,
            RecordingRun.id,
            info["manifest_sha256"].astext,
            RecordingRun.ended_at,
            confirmed_audio_clause(),
        ).where(dispatchable(tuple(sessions)), info["audio_batches"].as_integer() > 0)
    )
    empty = set(sessions)
    for sid, run_id, digest, ended, confirmed in runs:
        if ended is None or not confirmed or not digest or completed.get(run_id) != digest:
            empty.discard(sid)
    return empty


type SessionScan = Callable[[UUID, UUID | None], Awaitable[UUID | None]]


def account_scanner(
    runtime: TaskRuntime,
    stage: Stage,
    scan: SessionScan,
    wake: SummaryWake | None = None,
    interval: float = 1,
    observer: PipelineObserver | None = None,
    *,
    defer_history: bool = False,
    completed: dict[UUID, str] | None = None,
) -> Page:
    """一轮每场处理一页。单场的异常不会使其余账号停在同一游标。"""
    cursors: dict[UUID, UUID] = {}
    next_scan = 0.0
    history_due = 0.0
    retry_round = False

    async def run(after: UUID | None) -> UUID | None:
        nonlocal next_scan, history_due, retry_round
        sessions: list[UUID] = []
        empty: set[UUID] = set()
        following = after
        scanned = False
        if wake:
            # 定向唤醒与补扫共用同场游标。执行中收到的通知留至下一轮。
            for content in list(wake.pending)[:16]:
                wake.pending.pop(content)
                try:
                    async with runtime.database.session() as db:
                        selected = await authorized_session(db, content, stage)
                    if selected:
                        sessions.append(selected)
                except Exception as exc:
                    history_due = 0.0
                    logger.warning("接续核验失败 stage=%s error=%s", stage, type(exc).__name__)
            if wake.pending:
                wake.set()
        now = asyncio.get_running_loop().time()
        if not wake or now >= next_scan:
            async with runtime.database.session() as db:
                if (
                    defer_history
                    and after is None
                    and not sessions
                    and now < history_due
                    and await db.scalar(_RECENT_WORK) is False
                ):
                    count_activity(f"history.{stage}.skipped")
                    return None
                history_due = 0.0
                if after is None:
                    retry_round = False
                page, following = await eligible_page(db, stage, after)
                if defer_history and completed is not None and not retry_round:
                    # 定向通知和续页一律交给原来的扫描器；查询出错不得推断为空。
                    eligible = [sid for sid in page if sid not in cursors and sid not in sessions]
                    if len(eligible) > 1:
                        empty = await _empty_sessions(db, stage, eligible, completed)
                if defer_history and following is None and not retry_round:
                    history_due = now + HISTORY_SECONDS
            sessions.extend(page)
            scanned = not sessions
            next_scan = now + interval
        for session in dict.fromkeys(sessions):
            evidence = ScanPage(stage, session)
            try:
                if stage != "asr" and session in CONTENT_BY_SESSION:
                    async with runtime.database.session() as db:
                        if await batch_open(db, CONTENT_BY_SESSION[session]):
                            cursors.pop(session, None)
                            continue
                with evidence.tracking():
                    if session in empty:
                        count_activity(f"history.{stage}.empty")
                        cursor = None
                    else:
                        cursor = await scan(session, cursors.get(session))
                scanned = True
                if observer is not None:
                    observer.observe(evidence, datetime.now(UTC), complete=not cursor)
                if cursor or evidence.missing or evidence.unverified:
                    retry_round = True
                    history_due = 0.0
                if cursor:
                    cursors[session] = cursor
                else:
                    cursors.pop(session, None)
            except Exception as exc:
                retry_round = True
                history_due = 0.0
                # 已生成候选但建单失败时，仍然有本轮实际扫描的证据。
                if observer is not None and evidence.missing:
                    scanned = True
                    observer.observe(evidence, datetime.now(UTC), complete=False, retry=True)
                logger.warning(
                    "账号自动处理失败 stage=%s session=%s error=%s",
                    stage,
                    session,
                    type(exc).__name__,
                )
        if observer is not None and scanned:
            observer.success(stage, datetime.now(UTC))
        return following

    return run


@asynccontextmanager
async def live_maintenance(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    *,
    analysis: AnalysisHandler | None = None,
    recovery: RecoveryManager | None = None,
    samples: tuple[Batch, ...] = (),
    corrections: tuple[CorrectionSample, ...] = (),
    entities: tuple[EntitySample, ...] = (),
    real_asr_sessions: tuple[UUID, ...] = (),
    next_live: ASRNextLive | None = None,
    account_mode: bool = False,
    correction_pilot: CorrectionPilot | None = None,
    reading_layout_pilot: ReadingLayoutPilot | None = None,
    correction_seed_path: Path | None = None,
    notification_dsn: str | None = None,
) -> AsyncIterator[None]:
    """启动和回收独立扫描器。真实校对和分段仅扫描各自授权场次，样本任务独立运行。"""
    completed_manifests: dict[UUID, str] | None = (
        {} if real_asr_sessions or next_live or account_mode else None
    )

    async def audio(after: UUID | None) -> UUID | None:
        sessions = real_asr_sessions
        if next_live is not None:
            async with runtime.database.session() as db:
                selected = await resolve_next_live(db, next_live)
            if selected is None:
                return None
            sessions = (selected,)
        return await recover_page(
            runtime,
            providers,
            root,
            after=after,
            real_sessions=sessions,
            completed_manifests=completed_manifests,
        )

    async def holds(after: UUID | None) -> tuple[int, UUID | None]:
        return await release_terminal_holds(runtime.database, after=after)

    async def revisions(_: UUID | None) -> None:
        await scan_revisions(runtime, samples, include_new=True)

    async def correct(_: UUID | None) -> None:
        await scan_corrections(runtime, corrections)

    async def classify(_: UUID | None) -> None:
        await scan_entities(runtime, entities)

    wakes: dict[str, SummaryWake] = {}
    summary_wake = SummaryWake() if (analysis or account_mode) and notification_dsn else None
    if summary_wake:
        wakes["summary"] = summary_wake
        if account_mode:
            for name in ("real-correction", "reading-layout", "topics"):
                wakes[name] = SummaryWake()
            summary_wake.downstream = {
                "live_segment.asr": (wakes["real-correction"], wakes["reading-layout"]),
                "live_segment.correct": (wakes["reading-layout"], wakes["topics"]),
                "transcript.reading_layout": (wakes["topics"],),
            }

    observer = PipelineObserver({}, datetime.now(UTC))

    def scanner(name: str, stage: Stage, scan: SessionScan) -> Page:
        period = SCAN_SECONDS[name]
        observer.periods[stage] = period
        return account_scanner(
            runtime,
            stage,
            scan,
            wakes.get(name),
            period,
            observer,
            defer_history=stage in ("asr", "correction"),
            completed=completed_manifests,
        )

    stages: dict[str, Page | CountedPage] = {
        "recording": lambda after: reconcile_page(runtime.database, root, after=after),
        "audio": audio,
        "holds": holds,
        "index": lambda after: index_page(runtime, after=after),
        "reports": lambda after: schedule_page(runtime, after=after),
    }
    if recovery is not None:

        async def leases(_: UUID | None) -> None:
            await recovery.recover_expired_leases(limit=32, live_only=True)

        stages["expired-leases"] = leases
    if account_mode:
        if (
            next_live
            or real_asr_sessions
            or correction_pilot is None
            or reading_layout_pilot is None
            or correction_pilot.session_id != "account"
            or reading_layout_pilot.session_id != "account"
            or correction_seed_path is None
        ):
            raise ValueError("长期处理路由不完整")

        async def account_audio(session: UUID, after: UUID | None) -> UUID | None:
            return await recover_page(
                runtime,
                providers,
                root,
                after=after,
                real_sessions=(session,),
                completed_manifests=completed_manifests,
            )

        stages["audio"] = scanner("audio", "asr", account_audio)
    if corrections:
        stages["correction"] = correct
    if correction_pilot is not None and correction_seed_path is not None:
        seed = load_seed(correction_seed_path)

        async def real_correct(after: UUID | None) -> UUID | None:
            bound: CorrectionPilot | None = correction_pilot
            if next_live is not None:
                async with runtime.database.session() as db:
                    bound = await bind_text_pilot(db, correction_pilot, next_live)
            if bound is None:
                return None
            return await scan_real_correction(runtime, bound, seed, after)

        async def account_correct(session: UUID, after: UUID | None) -> UUID | None:
            return await scan_real_correction(
                runtime,
                correction_pilot.model_copy(update={"session_id": session}),
                seed,
                after,
                account_mode=True,
            )

        stages["real-correction"] = (
            scanner("real-correction", "correction", account_correct)
            if account_mode
            else real_correct
        )
    if reading_layout_pilot is not None:

        async def reading(after: UUID | None) -> UUID | None:
            bound: ReadingLayoutPilot | None = reading_layout_pilot
            paired = correction_pilot if correction_seed_path is not None else None
            if next_live is not None:
                async with runtime.database.session() as db:
                    bound = await bind_text_pilot(db, reading_layout_pilot, next_live)
                    if paired is not None:
                        paired = await bind_text_pilot(db, paired, next_live)
            if bound is None:
                return None
            return await scan_reading_layouts(
                runtime,
                bound,
                after,
                correction=paired,
                completed_manifests=completed_manifests
                if reading_layout_pilot.session_id == "next_live"
                else None,
            )

        async def account_read(session: UUID, after: UUID | None) -> UUID | None:
            async with runtime.database.session() as db:
                live = await db.get(LiveSession, session)
                if not live:
                    return None
                paired = await authorized_session(db, live.content_id, "correction")
            return await scan_reading_layouts(
                runtime,
                reading_layout_pilot.model_copy(update={"session_id": session}),
                after,
                account_mode=True,
                correction=correction_pilot.model_copy(update={"session_id": session})
                if correction_pilot and paired == session
                else None,
                completed_manifests=completed_manifests,
            )

        stages["reading-layout"] = (
            scanner("reading-layout", "reading", account_read) if account_mode else reading
        )
    if entities:
        stages["entities"] = classify
    if samples:
        stages["timeline"] = revisions
    if analysis:

        async def incremental(_: UUID | None) -> None:
            await analysis.scan(runtime, live=True)

        async def final(_: UUID | None) -> None:
            await analysis.scan(runtime, live=False)

        if account_mode:

            async def topics(session: UUID, _: UUID | None) -> None:
                await analysis.scan(runtime, live=True, selected=session)

            async def summarize(session: UUID, _: UUID | None) -> None:
                # 最终清单刚替换时，末批语音任务可能还没有入队。
                async with runtime.database.session() as db:
                    live = await db.get(LiveSession, session)
                    if not live or not live.ended_at:
                        return
                    if (
                        completed_manifests is not None
                        and await authorized_session(db, live.content_id, "asr") == session
                        and not await audio_drained(db, live, completed_manifests)
                    ):
                        return
                await analysis.scan(runtime, live=False, selected=session)

            stages["topics"] = scanner("topics", "timeline", topics)
            stages["summary"] = scanner("summary", "summary", summarize)
        else:
            stages.update({"topics": incremental, "summary": final})
    listener = (
        asyncio.create_task(
            listen_summary_transitions(notification_dsn, summary_wake),
            name="live-summary-transitions",
        )
        if summary_wake is not None and notification_dsn is not None
        else None
    )
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(
                    _poll(
                        name,
                        scan,
                        interval=SCAN_SECONDS[name],
                        wake=wakes.get(name),
                    ),
                    name=f"live-{name}",
                )
                for name, scan in stages.items()
            ]
            if recovery is not None:
                # 与租约检查同周期，独立运行，队列表故障不阻断业务租约处理。
                async def dispatches(_: UUID | None) -> None:
                    repaired = await recovery.recover_lost_dispatches(limit=32, live_only=True)
                    count_activity("scan.lost-dispatches.repaired", repaired)

                tasks.append(
                    group.create_task(
                        _poll(
                            "lost-dispatches", dispatches, interval=SCAN_SECONDS["expired-leases"]
                        ),
                        name="live-lost-dispatches",
                    )
                )
            if notification_dsn or account_mode:
                tasks.append(
                    group.create_task(observer.publish(runtime.database), name="pipeline-evidence")
                )
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
    finally:
        if listener is not None:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
