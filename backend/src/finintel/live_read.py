"""会话只读投影，供查询与 SSE 重建快照共用。"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field
from sqlalchemy import (
    ColumnElement,
    Integer,
    Select,
    Text,
    and_,
    case,
    cast,
    func,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.binding import public_nickname
from finintel.collection.live_sessions import NOT_RECORDED
from finintel.collection.poll_history import LivePollPage, poll_page
from finintel.db.base import UTCDateTime
from finintel.db.models import (
    Creator,
    Document,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    PlatformCredential,
    RecordingLease,
    RecordingRun,
    Report,
    ResourceRevision,
    Task,
)
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.heartbeat import count_activity, measure_activity
from finintel.history import live_delete_blocker, visible
from finintel.live_documents import mount_documents
from finintel.live_health import (
    RECONCILING,
    RECOVERED,
    StageHealth,
    live_task_state,
    stage_overview,
)
from finintel.processing_results import ProcessingSnapshot
from finintel.progress_reuse import Completed, CompletedProgress
from finintel.recording.lease import matching_video_end
from finintel.recording.live_hls import published_tail
from finintel.recording.quality import (
    RecordingQuality,
    RecordingRunTrace,
    StopReason,
    quality_columns,
    run_trace,
    summarize,
)
from finintel.recording.reclaim_status import cleanup_blocks, cleanup_columns
from finintel.recording.retirement import recording_files_retired
from finintel.recording.retry import automatic_retry
from finintel.search import contains, label_selected, search_terms
from finintel.task_stages import STAGE_ORDER, STAGE_SOURCE_KINDS, task_stage_expr
from finintel.timeline.progress import LiveAnalysisProgress, SummarySnapshot, read_progress
from finintel.timeline.transcript_final import WORKFLOW
from finintel.transcription.failed_asr import (
    FAILED_ASR_DELETE_BLOCKER,
    failed_asr_abandonable_for_delete,
)

SESSION_STATE_LABELS = {
    "LIVE": "直播中",
    "ACTIVE": "进行中",
    "SUSPECT_END": "等待下播确认",
    "FINALIZING": "收尾中",
    "CLOSED": "已结束",
    "INTERRUPTED": "已停止跟踪",
}

RECORDING_STATE_LABELS = {
    "NOT_RECORDED": "未录制",
    "STARTING": "启动中",
    "RECORDING": "录制中",
    "RECONNECT_WAIT": "等待重连",
    "RETRY_WAIT": "等待自动重试",
    "STOPPING": "封存中",
    "STOPPED": "已停止",
    "FAILED": "录制失败",
    "INTERRUPTED": "录制中断",
    "PERMISSION_REVIEW": "需核查权限",
}


_MONITOR_FAILURES = {
    "READ_FAILED": "读取直播状态失败",
    "READ_INVALID": "直播状态数据格式异常",
    "INVALID_RESPONSE": "平台响应异常",
    "NAV_TIMEOUT": "请求超时",
    "SERVER_ERROR": "平台服务异常",
    "NETWORK_INTERRUPTED": "网络中断",
    "NO_RESPONSE": "未及时取得直播状态",
    "OFFLINE_UNCONFIRMED": "尚未确认下播",
    "STATUS_UNKNOWN": "平台未返回明确直播状态",
    "REFLOW_UNKNOWN": "备用接口未确认直播状态",
    "PERMISSION_DENIED": "访问权限被拒绝",
    "SESSION_PERMISSION_DENIED": "平台拒绝身份检查，复核成功后恢复检测",
    "SESSION_STALE": "授权会话已失效",
    "SESSION_UNKNOWN": "授权状态待确认",
}


class LiveMonitor(BaseModel):
    account_id: UUID
    creator_id: UUID
    name: str
    platform_nickname: Annotated[str | None, BeforeValidator(public_nickname)] = None
    platform: Literal["bilibili", "douyin"]
    state: Literal["LIVE", "OFFLINE", "UNKNOWN"]
    reason: (
        Literal[
            "PENDING",
            "STALE",
            "AUTH",
            "AUTH_CHECKING",
            "BINDING",
            "LIMITED",
            "VERIFY",
            "ERROR",
            "PAUSED",
        ]
        | None
    )
    checked_at: AwareDatetime | None
    last_success_at: AwareDatetime | None
    next_poll_at: AwareDatetime | None
    failure_detail: str | None = None
    consecutive_failures: int = Field(default=0, ge=0)


class LiveMonitorPage(BaseModel):
    items: list[LiveMonitor]


def _monitor_reason(
    reason: str | None,
    last_success_at: datetime | None,
    now: datetime,
    credential_state: str | None,
    *,
    direct_verified: bool = False,
) -> str | None:
    """临时身份未知不伪装成检测失败；明确的其他状态仍原样保留。"""
    if reason is None and (
        last_success_at is None or last_success_at < now - timedelta(seconds=75)
    ):
        reason = "STALE"
    if credential_state == "UNKNOWN" and reason in (None, "STALE", "ERROR"):
        if reason is None and direct_verified:
            return None
        return "AUTH_CHECKING"
    return reason


async def monitor_page(db: AsyncSession) -> LiveMonitorPage:
    credentials = {
        row.platform: row
        for row in (
            await db.execute(
                select(
                    PlatformCredential.platform,
                    PlatformCredential.state,
                    PlatformCredential.id,
                    PlatformCredential.checked_at,
                ).where(PlatformCredential.revoked_at.is_(None))
            )
        ).all()
    }
    rows = await db.execute(
        select(PlatformAccount, Creator.name, MonitorCursor)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .outerjoin(
            MonitorCursor,
            and_(MonitorCursor.account_id == PlatformAccount.id, MonitorCursor.kind == "live"),
        )
        .where(Creator.active, Creator.archived_at.is_(None), PlatformAccount.live_enabled)
        .order_by(Creator.name, PlatformAccount.id)
    )
    items = []
    now = datetime.now(UTC)
    for account, name, saved in rows:
        cursor: MonitorCursor | None = saved
        if cursor and cursor.cursor_data.get("revision") != account.room_binding_revision:
            cursor = None
        data = cursor.cursor_data if cursor else {}
        reason = data.get("reason") if cursor else "PENDING"
        if cursor:
            credential = credentials.get(account.platform)
            direct_verified = bool(
                cursor.state in ("LIVE", "OFFLINE")
                and credential is not None
                and data.get("direct_credential")
                == {
                    "id": str(credential.id),
                    "checked_at": credential.checked_at.isoformat()
                    if credential.checked_at
                    else None,
                }
            )
            reason = _monitor_reason(
                reason,
                cursor.last_success_at,
                now,
                credential.state if credential is not None else None,
                direct_verified=direct_verified,
            )
        items.append(
            LiveMonitor.model_validate(
                dict(
                    account_id=account.id,
                    creator_id=account.creator_id,
                    name=name,
                    platform_nickname=(account.profile or {}).get("nickname"),
                    platform=account.platform,
                    state=cursor.state if cursor and not reason else "UNKNOWN",
                    reason=reason,
                    failure_detail=_MONITOR_FAILURES.get(data.get("diagnostic") or "")
                    if reason in ("ERROR", "PAUSED")
                    else None,
                    consecutive_failures=data.get("errors", 0),
                    checked_at=data.get("checked"),
                    last_success_at=cursor.last_success_at if cursor else None,
                    next_poll_at=cursor.next_poll_at if cursor else None,
                )
            )
        )
    return LiveMonitorPage(items=items)


class ReadingStage(BaseModel):
    kind: str
    state: Literal[
        "RECONCILING", "FAILED", "RUNNING", "PENDING", "RECOVERED", "SUCCESS", "CANCELLED"
    ]
    has_report: bool = False


class SessionView(BaseModel):
    id: UUID
    creator_id: UUID
    creator_name: str
    platform_nickname: Annotated[str | None, BeforeValidator(public_nickname)] = None
    title: str | None = None
    avatar_account_id: UUID | None
    content_id: UUID
    platform: Literal["bilibili", "douyin"]
    platform_state: Literal["LIVE", "OFFLINE", "UNKNOWN"]
    session_state: str
    recording_state: str
    ai_state: str = "UNKNOWN"
    reading_stages: list[ReadingStage] = Field(default_factory=list)
    started_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    recorded_ms: int = Field(ge=0)
    recording_stop_reason: StopReason | None = None
    recording_validation_state: Literal["PENDING", "PARTIAL"] | None = None
    recording_input_stalled: bool = False
    recording_live_after_stop: bool = False
    reconnect_attempt: int = Field(default=0, ge=0)
    recording_estimate_ms: int | None = Field(default=None, ge=0)
    recording_elapsed_ms: int = Field(default=0, ge=0)
    recording_elapsed_estimate_ms: int | None = Field(default=None, ge=0)
    lag_ms: int | None = None
    revision: int = Field(ge=0)
    detected_at: AwareDatetime


class LiveTaskGroup(BaseModel):
    kind: Literal[
        "live_segment.asr",
        "live_segment.correct",
        "transcript.reading_layout",
        "timeline.delta",
        "live.topics",
    ]
    state: Literal["PENDING", "RUNNING", "PARTIAL_SUCCESS", "FAILED"]
    count: int = Field(ge=1)
    task_id: UUID


class SessionDetail(SessionView):
    processing: ProcessingSnapshot | None = None
    processing_media: LiveAnalysisProgress | None = None
    stage_health: list[StageHealth] = Field(default_factory=list)
    task_groups: list[LiveTaskGroup] = Field(default_factory=list)
    analysis_progress: LiveAnalysisProgress | None = None
    recording_quality: RecordingQuality | None = None
    recording_sampled_at: AwareDatetime | None = None
    recording_lease_valid: bool | None = None
    recording_cleanup_blocks: list[str] = Field(default_factory=list)
    recording_reclaimed_bytes: int | None = Field(default=None, ge=0)
    recording_runs: list[RecordingRunTrace] = Field(default_factory=list)
    poll_last_success_at: AwareDatetime | None = None
    poll_next_at: AwareDatetime | None = None
    delete_blocker: str | None
    failed_asr_abandon_count: int = Field(default=0, ge=0)


class SessionPage(BaseModel):
    total_count: int = Field(ge=0)
    items: list[SessionView]
    next_cursor: str | None


def _observed_stamp(value: ColumnElement[str]) -> ColumnElement[datetime | None]:
    """历史运行可能缺少时区或时间无效。只转换可解析的带时区收件证据。"""
    valid = and_(
        value.regexp_match(r"(Z|[+-][0-9]{2}:[0-9]{2})$"),
        func.pg_input_is_valid(value, "timestamptz"),
    )
    return case((valid, cast(value, UTCDateTime)))


def _input_stalled() -> ColumnElement[bool]:
    # FLV 和 HLS 都由录制器按实际媒体节奏判定超时。只看当前运行的时间顺序，
    # FLV 恢复后的首包证据可能先于下一次原件心跳到达。
    info = RecordingRun.process_info
    last = func.greatest(
        RecordingRun.started_at,
        _observed_stamp(info["input_last_media_at"].astext),
        _observed_stamp(info["stream_first_media_after_reconnect_at"].astext),
    )
    return and_(
        LiveSession.state == "ACTIVE",
        LiveSession.ended_at.is_(None),
        RecordingRun.state == "RECORDING",
        RecordingRun.ended_at.is_(None),
        info["continuous"].astext == "true",
        info["manual_stop"].astext.is_distinct_from("true"),
        info["stop_reason"].astext.is_distinct_from("MANUAL"),
        _observed_stamp(info["media_stall_at"].astext).between(last, func.statement_timestamp()),
    )


def _latest_run_query() -> Any:
    return (
        select(
            RecordingRun.id.label("run_id"),
            RecordingRun.run_no,
            RecordingRun.state,
            RecordingRun.process_info["stop_reason"].astext.label("stop_reason"),
            RecordingRun.process_info["manual_stop"].astext.label("manual_stop"),
            RecordingRun.process_info["reconnect_attempt"].astext.label("attempt"),
            RecordingRun.started_at,
            RecordingRun.ended_at,
            RecordingRun.process_info["start_ms"].astext.label("origin"),
            RecordingRun.process_info["last_end_ms"].astext.label("checkpoint"),
            RecordingRun.process_info["continuous"].label("continuous"),
            RecordingRun.process_info["hls_tail"].label("hls_tail"),
            RecordingRun.process_info.label("run_info"),
            _input_stalled().label("input_stalled"),
            RecordingLease.heartbeat_at,
            RecordingLease.expires_at,
            select(MediaSegment.id)
            .where(MediaSegment.run_id == RecordingRun.id, MediaSegment.track == "video")
            .correlate(RecordingRun)
            .exists()
            .label("registered"),
        )
        .outerjoin(
            RecordingLease,
            and_(
                RecordingLease.session_id == RecordingRun.session_id,
                RecordingLease.fence == RecordingRun.fence,
                RecordingLease.owner_id == cast(RecordingRun.id, Text),
            ),
        )
        .where(RecordingRun.session_id == LiveSession.id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
        .correlate(LiveSession)
        .lateral()
    )


def _recorded_duration_query() -> Any:
    # 仅统计已登记的视频段，排除并行音轨和断流等待时间。
    return (
        select(func.sum(MediaSegment.end_ms - MediaSegment.start_ms))
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(RecordingRun.session_id == LiveSession.id, MediaSegment.track == "video")
        .scalar_subquery()
    )


def _recording_span_query() -> Any:
    """首次登记视频到末次登记视频的实际场次跨度，包含中断缺口。"""
    return (
        select(func.coalesce(func.max(MediaSegment.end_ms) - func.min(MediaSegment.start_ms), 0))
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(RecordingRun.session_id == LiveSession.id, MediaSegment.track == "video")
        .scalar_subquery()
    )


def _recording_bound_query(*, start: bool) -> Any:
    expression = func.min(MediaSegment.start_ms) if start else func.max(MediaSegment.end_ms)
    return (
        select(expression)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(RecordingRun.session_id == LiveSession.id, MediaSegment.track == "video")
        .scalar_subquery()
    )


def _platform_state() -> ColumnElement[str]:
    """排空期间会话保留上次状态，展示和搜索优先使用同场监控观测。"""
    now = func.statement_timestamp()
    current = and_(
        MonitorCursor.cursor_data["reason"].astext.is_(None),
        MonitorCursor.last_success_at.between(now - timedelta(seconds=75), now),
        or_(
            MonitorCursor.state == "OFFLINE",
            and_(
                MonitorCursor.state == "LIVE",
                MonitorCursor.cursor_data["provider_room_id"].astext.is_not_distinct_from(
                    LiveSession.external_session_key
                ),
            ),
        ),
    )
    return case(
        (MonitorCursor.id.is_(None), LiveSession.platform_state),
        (current, MonitorCursor.state),
        else_="UNKNOWN",
    )


def _live_after_stop(latest: Any) -> ColumnElement[bool]:
    started = _observed_stamp(MonitorCursor.cursor_data["probe_started_at"].astext)
    return and_(
        MonitorCursor.state == "LIVE",
        MonitorCursor.last_success_at > latest.c.ended_at,
        or_(
            MonitorCursor.cursor_data["probe_started_at"].is_(None),
            and_(started > latest.c.ended_at, started <= MonitorCursor.last_success_at),
        ),
    )


def _live_search_clause(term: str, latest: Any, duration: Any) -> Any:
    """匹配列表实际展示及可检索的字段，保持与 Web 侧即时筛选语义一致。"""
    platform_state = _platform_state()
    active = and_(LiveSession.state == "ACTIVE", LiveSession.ended_at.is_(None))
    stalled = func.coalesce(latest.c.input_stalled, False)
    recorded = func.coalesce(duration, 0)
    # 媒体自然结束时要等到停录之后的新观测，不能沿用此前的 LIVE。
    awaiting_eof = and_(
        latest.c.state.is_not_distinct_from("STOPPED"),
        or_(
            latest.c.stop_reason.is_not_distinct_from("STREAM_ENDED"),
            and_(latest.c.stop_reason == "OFFLINE", platform_state == "UNKNOWN"),
        ).is_(True),
        latest.c.manual_stop.is_distinct_from("true"),
        or_(
            recorded > 0,
            latest.c.run_info["deferred_archive"].astext.is_not(None),
            latest.c.stop_reason == "OFFLINE",
        ),
        or_(platform_state != "LIVE", _live_after_stop(latest).is_not(True)),
    )
    clauses: list[Any] = [
        contains(LiveSession.id, term),
        contains(LiveSession.platform_title, term),
        contains(Creator.name, term),
        contains(PlatformAccount.profile["nickname"].astext, term),
        contains(PlatformAccount.platform, term),
        contains(LiveSession.state, term),
        contains(platform_state, term),
        contains(LiveSession.started_at, term),
        contains(LiveSession.ended_at, term),
        contains(LiveSession.detected_at, term),
    ]
    for column in (LiveSession.started_at, LiveSession.ended_at, LiveSession.detected_at):
        clauses.append(
            contains(
                func.to_char(func.timezone("Asia/Shanghai", column), "YYYY/MM/DD HH24:MI:SS"), term
            )
        )
    for platform, label in (("bilibili", "B站"), ("douyin", "抖音")):
        if label_selected(term, platform, label):
            clauses.append(PlatformAccount.platform == platform)
    for state, label in SESSION_STATE_LABELS.items():
        if not label_selected(term, label):
            continue
        if state == "LIVE":
            clauses.append(and_(active, platform_state == "LIVE", ~awaiting_eof))
        else:
            clauses.append(LiveSession.state == state)
    if label_selected(term, "直播状态待确认"):
        clauses.append(and_(active, platform_state == "UNKNOWN", ~awaiting_eof))
    if label_selected(term, "等待下播确认"):
        clauses.append(and_(active, or_(platform_state == "OFFLINE", awaiting_eof)))
    if label_selected(term, "媒体接收停滞"):
        clauses.append(stalled)
    if label_selected(term, "进行中"):
        clauses.append(LiveSession.state == "ACTIVE")
    if label_selected(term, "手动停录"):
        clauses.append(
            and_(
                latest.c.state.in_(("STOPPED", "RECONNECT_WAIT")),
                latest.c.manual_stop == "true",
            )
        )
    for state, label in RECORDING_STATE_LABELS.items():
        if label_selected(term, label):
            match = latest.c.state == state
            clauses.append(and_(match, ~stalled) if state == "RECORDING" else match)
    if label_selected(term, "已录制"):
        clauses.append(recorded > 0)
    if label_selected(term, "直播标题未获取"):
        clauses.append(LiveSession.platform_title.is_(None))
    if label_selected(term, "平台昵称未获取"):
        clauses.append(PlatformAccount.profile["nickname"].astext.is_(None))
    return or_(*clauses)


def live_search_filter(query: str | None, latest: Any, duration: Any) -> Any | None:
    terms = search_terms(query)
    if not terms:
        return None
    return and_(*(_live_search_clause(term, latest, duration) for term in terms))


def session_query(
    latest: Any | None = None,
    duration: Any | None = None,
    elapsed: Any | None = None,
    registered_start: Any | None = None,
    registered_end: Any | None = None,
) -> Select[*tuple[Any, ...]]:
    latest = latest if latest is not None else _latest_run_query()
    duration = duration if duration is not None else _recorded_duration_query()
    elapsed = elapsed if elapsed is not None else _recording_span_query()
    registered_start = (
        registered_start if registered_start is not None else _recording_bound_query(start=True)
    )
    registered_end = (
        registered_end if registered_end is not None else _recording_bound_query(start=False)
    )
    return (
        select(
            LiveSession.id,
            LiveSession.creator_id,
            Creator.name.label("creator_name"),
            PlatformAccount.profile["nickname"].label("platform_nickname"),
            LiveSession.platform_title.label("title"),
            # 历史场次只认原绑定，关闭监控本身不解除绑定。
            case(
                (
                    and_(
                        Creator.active,
                        Creator.archived_at.is_(None),
                        PlatformAccount.archived_at.is_(None),
                    ),
                    LiveSession.account_id,
                )
            ).label("avatar_account_id"),
            LiveSession.content_id,
            PlatformAccount.platform,
            _platform_state().label("platform_state"),
            LiveSession.state.label("session_state"),
            func.coalesce(latest.c.state, NOT_RECORDED).label("recording_state"),
            func.coalesce(latest.c.input_stalled, False).label("recording_input_stalled"),
            case(
                (latest.c.manual_stop == "true", "MANUAL"),
                (latest.c.state == "PERMISSION_REVIEW", "PERMISSION_DENIED"),
                (
                    latest.c.stop_reason.in_(
                        (
                            "NETWORK",
                            "TIMEOUT",
                            "STREAM_ENDED",
                            "STATUS_STALE",
                            "AUTH_UNKNOWN",
                            "AUTH_BLOCKED",
                            "OFFLINE",
                            "TARGET_CHANGED",
                            "MANUAL",
                            "PERMISSION_DENIED",
                            "PRECHECK",
                            "STORAGE",
                            "FAILURE",
                        )
                    ),
                    latest.c.stop_reason,
                ),
            ).label("recording_stop_reason"),
            func.greatest(func.coalesce(cast(latest.c.attempt, Integer), 0), 0).label(
                "reconnect_attempt"
            ),
            latest.c.started_at.label("run_started"),
            latest.c.ended_at.label("run_ended"),
            latest.c.origin,
            latest.c.checkpoint,
            latest.c.continuous,
            latest.c.hls_tail,
            # 自动重试和结束事件后的恢复投影必须读取真实运行信息；仅存在于
            # 最新运行子查询而未出现在最终 SELECT 时，row 中始终为空。
            latest.c.run_id,
            latest.c.run_no,
            _live_after_stop(latest).label("live_after_stop"),
            latest.c.run_info,
            select(1)
            .select_from(RecordingRun)
            .where(
                RecordingRun.session_id == LiveSession.id,
                ~recording_files_retired(),
                or_(
                    RecordingRun.process_info["deferred_archive"].astext.is_not(None),
                    and_(
                        RecordingRun.state == "INTERRUPTED",
                        RecordingRun.process_info["stop_error_stage"].astext == "FINALIZE",
                        ~select(MediaSegment.id)
                        .where(
                            MediaSegment.run_id == RecordingRun.id, MediaSegment.track == "video"
                        )
                        .correlate(RecordingRun)
                        .exists(),
                    ),
                ),
            )
            .correlate(LiveSession)
            .exists()
            .label("archive_pending"),
            latest.c.registered,
            latest.c.heartbeat_at,
            latest.c.expires_at,
            func.statement_timestamp().label("sampled"),
            LiveSession.started_at,
            LiveSession.ended_at,
            func.coalesce(duration, 0).label("recorded_ms"),
            func.coalesce(elapsed, 0).label("recording_elapsed_ms"),
            registered_start.label("registered_start_ms"),
            registered_end.label("registered_end_ms"),
            func.coalesce(ResourceRevision.revision, 0).label("revision"),
            LiveSession.detected_at,
        )
        .where(visible("live", LiveSession.id))
        .select_from(LiveSession)
        .outerjoin(latest, true())
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(
            MonitorCursor,
            and_(
                LiveSession.state == "ACTIVE",
                LiveSession.ended_at.is_(None),
                PlatformAccount.live_enabled,
                MonitorCursor.account_id == LiveSession.account_id,
                MonitorCursor.kind == "live",
                MonitorCursor.cursor_data["session_id"].astext == cast(LiveSession.id, Text),
                MonitorCursor.cursor_data["revision"]
                == func.to_jsonb(PlatformAccount.room_binding_revision),
            ),
        )
        .join(Creator, Creator.id == LiveSession.creator_id)
        .outerjoin(
            ResourceRevision,
            and_(
                ResourceRevision.resource_type == "live_session",
                ResourceRevision.resource_key == cast(LiveSession.id, Text),
            ),
        )
        .order_by(LiveSession.detected_at.desc(), LiveSession.id.desc())
    )


PENDING_STATES = {
    "PENDING",
    "QUEUED",
    "WAITING_DEPENDENCY",
    "WAITING_BUDGET",
    "WAITING_AUTH",
    "RETRY_WAITING",
}


def detail_query(session_id: UUID) -> Select[*tuple[Any, ...]]:
    return (
        session_query()
        .add_columns(
            *quality_columns(),
            *cleanup_columns(),
            MonitorCursor.last_success_at.label("poll_last_success_at"),
            MonitorCursor.next_poll_at.label("poll_next_at"),
        )
        .where(LiveSession.id == session_id)
    )


def _group_state(state: str) -> str:
    if state in PENDING_STATES or state == RECONCILING:
        return "PENDING"
    if state == "PARTIAL_SUCCESS":
        return "FAILED"
    return state


def document_state(states: list[str]) -> str:
    """只汇总当前交付。仍有在途任务时展示运行或等待，保留逐阶段真实失败。"""
    observed = {_group_state(state) for state in states} - {"CANCELLED", RECOVERED}
    for state in ("RUNNING", "PENDING", "FAILED", "SUCCESS"):
        if state in observed:
            return state
    return "UNKNOWN"


def _task_groups(tasks: list[tuple[str, str, UUID]]) -> list[LiveTaskGroup]:
    groups: dict[tuple[str, str], LiveTaskGroup] = {}
    for kind, raw_state, task_id in tasks:
        state = _group_state(raw_state)
        if kind == "live.summary" or state in ("SUCCESS", "CANCELLED", RECOVERED):
            continue
        key = kind, state
        if key in groups:
            groups[key].count += 1
        else:
            groups[key] = LiveTaskGroup.model_validate(
                {"kind": kind, "state": state, "count": 1, "task_id": task_id}
            )
    return list(groups.values())


def _report_pointer() -> ColumnElement[bool]:
    """仅查当前版本指针，不在列表展开正文、引用和覆盖明细。"""
    return (
        select(Report.document_id)
        .join(Document, Document.id == Report.document_id)
        .join(LiveSession, LiveSession.content_id == Report.content_id)
        .where(
            Report.content_id == Task.content_id,
            Report.kind == "live_transcript",
            Report.report_key == WORKFLOW + ":" + cast(LiveSession.id, Text),
            Document.content_id == Task.content_id,
            Document.kind == "report",
            Document.state == "active",
            Document.current_version_id.is_not(None),
            Task.result_manifest["result_version_ids"]
            == func.jsonb_build_array(cast(Document.current_version_id, Text)),
        )
        .correlate(Task)
        .exists()
    )


async def _page_task_states(db: AsyncSession, views: list[SessionView]) -> None:
    """只核对本页，按场次与状态去重，不拉取分片明细，也不增加快照轮询的开销。"""
    if not views:
        return
    contents = list(dict.fromkeys(view.content_id for view in views))
    stage = task_stage_expr()
    pointer = case(
        (
            and_(stage == "live.summary", Task.state.in_(("SUCCESS", "PARTIAL_SUCCESS"))),
            _report_pointer(),
        ),
        else_=False,
    )
    query = (
        select(Task.content_id, stage, live_task_state(contents), pointer)
        .where(
            Task.content_id.in_(contents),
            Task.kind.in_(STAGE_SOURCE_KINDS),
            stage.in_(STAGE_ORDER),
        )
        .distinct()
    )
    states: dict[UUID, dict[str, set[str]]] = {}
    reports: set[UUID] = set()
    for content, kind, state, pointer_matches in await db.execute(query):
        if content is not None:
            states.setdefault(content, {}).setdefault(kind, set()).add(state)
            if pointer_matches and state == "SUCCESS":
                reports.add(content)
    for view in views:
        grouped = states.get(view.content_id, {})
        view.ai_state = document_state([state for group in grouped.values() for state in group])
        view.reading_stages = []
        for kind in STAGE_ORDER:
            group = grouped.get(kind, set())
            observed = {s if s == RECONCILING else _group_state(s) for s in group}
            # 整场汇总仍按活动优先，阅读入口优先提示待对账和未恢复失败。
            for status in (
                RECONCILING,
                "FAILED",
                "RUNNING",
                "PENDING",
                RECOVERED,
                "SUCCESS",
                "CANCELLED",
            ):
                if status in observed:
                    view.reading_stages.append(
                        ReadingStage.model_validate(
                            {
                                "kind": kind,
                                "state": status,
                                "has_report": kind == "live.summary" and view.content_id in reports,
                            }
                        )
                    )
                    break


def _automatic_retry_pending(view: SessionView, row: Any) -> bool:
    """把仍可自动续录的临时失败投影为等待重试，不改写原始运行事实。"""
    info = row.get("run_info")
    identity = info.get("auto_identity") if isinstance(info, dict) else None
    if (
        view.recording_state not in ("FAILED", "INTERRUPTED", "STOPPED")
        or view.session_state != "ACTIVE"
        or view.platform_state == "OFFLINE"
        or view.recording_stop_reason == "OFFLINE"
        or view.ended_at is not None
        or not isinstance(info, dict)
        or not isinstance(identity, str)
        or not identity
        or row.get("run_id") is None
        or row.get("run_no") is None
        or row.get("run_started") is None
        or row.get("run_ended") is None
        or row.get("sampled") is None
    ):
        return False
    # 自然 EOF 后等监控重新确认同场 LIVE。历史累计重试次数不能代替新观测。
    if (
        view.recording_state == "STOPPED"
        and view.recording_stop_reason == "STREAM_ENDED"
        and (view.recorded_ms > 0 or isinstance(info.get("deferred_archive"), dict))
        and (view.platform_state != "LIVE" or row.get("live_after_stop") is not True)
    ):
        return False
    run = RecordingRun(
        id=row["run_id"],
        session_id=view.id,
        run_no=row["run_no"],
        fence=0,
        state=view.recording_state,
        started_at=row["run_started"],
        ended_at=row["run_ended"],
        process_info=info,
    )
    return automatic_retry(run, identity, row["sampled"]) is not None


def _recovered_tail(view: SessionView, row: Any) -> bool:
    """只读把结束事件后成功恢复完整尾段的失败运行显示为已恢复。"""
    info = row.get("run_info")
    if (
        view.recording_state != "INTERRUPTED"
        or view.session_state != "CLOSED"
        or not isinstance(info, dict)
    ):
        return False
    independent = info.get("independent_video_recovery")
    if isinstance(independent, dict):
        # 独立录像恢复只改变回放投影，原失败及清理保护继续保留。
        videos = independent.get("videos")
        correction = independent.get("after_end")
        return bool(
            row.get("registered") is True
            and view.recorded_ms > 0
            and view.ended_at
            and info.get("media_validation_state") == "PARTIAL"
            and isinstance(correction, dict)
            and correction.get("event_id")
            and isinstance(videos, list)
            and videos
            and len(videos) == info.get("recovered_videos")
            and isinstance(videos[-1], dict)
            and matching_video_end(videos[-1].get("end_ms"), info.get("recovered_video_end_ms"))
        )
    recovery = info.get("video_tail_recovery")
    return bool(
        isinstance(recovery, dict)
        and recovery.get("after_live_end") is True
        and type(recovery.get("added")) is int
        and recovery["added"] > 0
        and matching_video_end(recovery.get("end_ms"), info.get("recovered_video_end_ms"))
    )


async def sessions(db: AsyncSession, query: Select[*tuple[Any, ...]]) -> list[SessionView]:
    return [_session_view(row) for row in (await db.execute(query)).mappings()]


def _session_view(row: Any) -> SessionView:
    view = SessionView.model_validate(row)
    view.recording_live_after_stop = (
        view.platform_state == "LIVE" and row.get("live_after_stop") is True
    )
    info = row.get("run_info")
    if isinstance(info, dict) and info.get("media_validation_state") in ("PENDING", "PARTIAL"):
        view.recording_validation_state = info["media_validation_state"]
    if row.get("archive_pending") is True:
        view.recording_validation_state = "PENDING"
    # 封存与归档登记是两个事务。对尚无登记片段的已封存运行沿用最后确认值。
    if (
        view.recording_state == "STOPPED"
        and isinstance(info, dict)
        and isinstance(info.get("deferred_archive"), dict)
        and not row.get("registered")
    ):
        confirmed = info.get("recorded_media_ms")
        if type(confirmed) is int and 0 < confirmed <= 0xFFFFFFFF:
            view.recorded_ms += confirmed
    if _recovered_tail(view, row):
        view.recording_state = "RECOVERED"
        view.recording_stop_reason = None
    elif _automatic_retry_pending(view, row):
        view.recording_state = "RETRY_WAIT"
    if (
        view.recording_state in ("RECORDING", "STOPPING")
        and row["run_ended"] is None
        and not row["registered"]
    ):
        apply_progress(
            view,
            origin=row["origin"],
            checkpoint=row["checkpoint"],
            started=row["run_started"],
            heartbeat=row["heartbeat_at"],
            expires=row["expires_at"],
            sampled=row["sampled"],
            continuous=row["continuous"] is True,
            tail=row["hls_tail"],
            recorded_media=info.get("recorded_media_ms") if isinstance(info, dict) else None,
            input_elapsed=info.get("input_elapsed_ms") if isinstance(info, dict) else None,
            registered_start=row["registered_start_ms"],
            registered_end=row["registered_end_ms"],
        )
    return view


def apply_progress(
    view: SessionView,
    *,
    origin: str | None,
    checkpoint: str | None,
    started: datetime,
    heartbeat: datetime | None,
    expires: datetime | None,
    sampled: datetime,
    continuous: bool = False,
    tail: object = None,
    input_elapsed: object = None,
    recorded_media: object = None,
    registered_start: int | None = None,
    registered_end: int | None = None,
) -> None:
    """分别投影真实媒体累计与含缺口的场次跨度；短时估算只延长尚未确认的尾片。"""
    if not origin or not origin.isdecimal() or len(origin) > 18:
        return
    confirmed = 0
    if checkpoint is not None:
        if not checkpoint.isdecimal() or len(checkpoint) > 18 or int(checkpoint) < int(origin):
            return
        confirmed = int(checkpoint) - int(origin)
    # 旧检查点没有分片累计值，沿用原口径。新检查点不把片间空档算作媒体。
    view.recorded_ms += (
        recorded_media
        if type(recorded_media) is int and 0 <= recorded_media <= confirmed
        else confirmed
    )
    view.recording_elapsed_ms = confirmed_elapsed(
        int(origin), confirmed, registered_start, registered_end
    )
    if (
        view.recording_state != "RECORDING"
        or view.recording_input_stalled
        or view.session_state != "ACTIVE"
        or view.platform_state != "LIVE"
        or not heartbeat
        or not expires
        or expires <= sampled
        or sampled - heartbeat > timedelta(seconds=12)
    ):
        return
    if continuous:
        # 连续录制采用逐片发布的真实媒体边界，不把取流预检耗时计入估算。
        # 批量确认值仍以不可变清单为准，尾片仅为播放器和计时提供进度。
        end = int(origin) + confirmed
        parts = published_tail(tail, end, int(origin))
        if parts is None and type(input_elapsed) is int and 0 < input_elapsed <= 0xFFFFFFFF:
            longer = published_tail(tail, end, int(origin), max_part_ms=input_elapsed)
            if longer and longer[-1][1] <= int(origin) + input_elapsed:
                parts = longer
        if parts is None:
            return
        if parts:
            end = parts[-1][1]
        if (
            view.recording_validation_state == "PENDING"
            and type(input_elapsed) is int
            and 0 <= input_elapsed <= 0xFFFFFFFF
            and int(origin) + input_elapsed > end
        ):
            # 媒体核验延期时以已写入原始输入的实际时间跨度显示估算，
            # 不推进可信播放索引、已核验时长或正式归档。
            view.recording_elapsed_estimate_ms = confirmed_elapsed(
                int(origin), input_elapsed, registered_start, registered_end
            )
            return
        if end > int(origin):
            view.recording_estimate_ms = view.recorded_ms + min(
                35_000, sum(right - left for left, right, _, _ in parts)
            )
            view.recording_elapsed_estimate_ms = confirmed_elapsed(
                int(origin), end - int(origin), registered_start, registered_end
            )
        return
    # 兼容旧试录。心跳并不证明媒体仍在增长。
    elapsed = int((sampled - started).total_seconds() * 1000)
    if 0 <= elapsed < confirmed + 35_000:
        view.recording_estimate_ms = view.recorded_ms + max(0, elapsed - confirmed)
        view.recording_elapsed_estimate_ms = view.recording_elapsed_ms + (
            view.recording_estimate_ms - view.recorded_ms
        )


def confirmed_elapsed(
    origin: int, confirmed: int, registered_start: int | None, registered_end: int | None
) -> int:
    """本次活动运行确认进度与历史登记区间合并后的场次时间跨度。"""
    current_end = origin + confirmed
    first = origin if registered_start is None else min(registered_start, origin)
    last = current_end if registered_end is None else max(registered_end, current_end)
    return max(0, last - first)


ListState = Literal["ACTIVE", "CLOSED", "INTERRUPTED", "recorded", "recording_error"]


async def _filter_sessions(
    db: AsyncSession, query: Select[*tuple[Any, ...]], state: ListState, latest: Any, duration: Any
) -> Select[*tuple[Any, ...]]:
    if state == "ACTIVE":
        return query.where(LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")))
    if state == "recorded":
        # 仅未登记尾片可能由 _session_view 补足已确认时长。
        candidates = query.where(
            ~latest.c.registered,
            or_(
                latest.c.state.in_(("RECORDING", "STOPPING")),
                and_(
                    latest.c.state == "STOPPED", latest.c.run_info["deferred_archive"].is_not(None)
                ),
            ),
        )
        extra = [row.id for row in await sessions(db, candidates) if row.recorded_ms > 0]
        return query.where(or_(duration > 0, LiveSession.id.in_(extra)))
    if state == "recording_error":
        errors = ("FAILED", "INTERRUPTED", "PERMISSION_REVIEW")
        failures = query.where(latest.c.state.in_(errors))
        # 等待自动续录和已恢复的尾片不属于异常，复用列表投影，避免复制重试规则。
        candidates = failures.where(
            or_(
                LiveSession.state == "ACTIVE",
                and_(
                    LiveSession.state == "CLOSED",
                    latest.c.state == "INTERRUPTED",
                    or_(
                        latest.c.run_info["video_tail_recovery"].is_not(None),
                        latest.c.run_info["independent_video_recovery"].is_not(None),
                    ),
                ),
            )
        )
        omit = [
            row.id for row in await sessions(db, candidates) if row.recording_state not in errors
        ]
        return failures.where(LiveSession.id.not_in(omit))
    return query.where(LiveSession.state == state)


def build_live_router(
    database: Database, require_session: Callable[..., Awaitable[Any]]
) -> APIRouter:
    router = APIRouter(tags=["live"], dependencies=[Depends(require_session)])
    # 多标签恢复会同时重读长场。在打开事务前排队，给其他 API 留出连接。
    # 不跨请求复用结果，排到后重新核验可见性、当前版本和任务状态。
    detail_slots = asyncio.Semaphore(2)
    completed = CompletedProgress()
    pending: dict[tuple[UUID, bool], asyncio.Task[SessionDetail]] = {}

    @router.get("/live-sessions/{session_id}/polls", operation_id="listLivePolls")
    async def list_live_polls(session_id: UUID, before: UUID | None = None) -> LivePollPage:
        async with database.session() as db:
            return await poll_page(db, session_id, before)

    @router.get("/live-monitors", operation_id="listLiveMonitors")
    async def list_monitors() -> LiveMonitorPage:
        async with database.session() as db:
            return await monitor_page(db)

    @router.get("/live-sessions", operation_id="listLive")
    async def list_live(
        state: ListState | None = None,
        platform: Literal["bilibili", "douyin"] | None = None,
        exclude_id: Annotated[list[UUID] | None, Query(max_length=100)] = None,
        creator_id: UUID | None = None,
        since: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        to: AwareDatetime | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: UUID | None = None,
    ) -> SessionPage:
        latest = _latest_run_query()
        duration = _recorded_duration_query()
        query = session_query(latest, duration)
        if platform:
            query = query.where(PlatformAccount.platform == platform)
        if exclude_id:
            query = query.where(LiveSession.id.not_in(exclude_id))
        if since and to and since >= to:
            raise HTTPException(422, "时间范围无效")
        if creator_id:
            query = query.where(LiveSession.creator_id == creator_id)
        if since:
            query = query.where(LiveSession.detected_at >= since)
        if to:
            query = query.where(LiveSession.detected_at < to)
        if (search := live_search_filter(q, latest, duration)) is not None:
            query = query.where(search)
        async with database.session() as db:
            await page_snapshot(db)
            if state:
                query = await _filter_sessions(db, query, state, latest, duration)
            total = await count_matches(db, query)
            if cursor:
                detected = await db.scalar(
                    select(LiveSession.detected_at).where(LiveSession.id == cursor)
                )
                if detected is None:
                    raise HTTPException(422, "直播分页游标失效")
                query = query.where(
                    tuple_(LiveSession.detected_at, LiveSession.id) < (detected, cursor)
                )
            rows = await sessions(db, query.limit(limit + 1))
            await _page_task_states(db, rows[:limit])
        return SessionPage(
            total_count=total,
            items=rows[:limit],
            next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
        )

    @router.get("/live-sessions/{session_id}", operation_id="getLive")
    async def get_live(session_id: UUID, include_processing: bool = False) -> SessionDetail:
        # FastAPI 已逐请求鉴权。仅合并尚未开启快照的同场同类读取。
        key = session_id, include_processing
        work = pending.get(key)
        if work is None:
            work = asyncio.create_task(load_detail(session_id, include_processing))
            pending[key] = work
        else:
            count_activity("progress.join")
        return (await asyncio.shield(work)).model_copy(deep=True)

    async def load_detail(session_id: UUID, include_processing: bool) -> SessionDetail:
        key = session_id, include_processing
        try:
            with measure_activity("progress.queue"):
                await detail_slots.acquire()
        finally:
            pending.pop(key, None)
        try:
            async with database.session() as db:
                with measure_activity("progress.detail"):
                    return await read_detail(db, session_id, include_processing)
        finally:
            detail_slots.release()

    async def read_detail(
        db: AsyncSession, session_id: UUID, include_processing: bool
    ) -> SessionDetail:
        with measure_activity("progress.connection"):
            await page_snapshot(db)
        transaction = db.get_transaction()
        rows = list((await db.execute(detail_query(session_id))).mappings())
        if not rows:
            raise HTTPException(404, "未找到直播会话")
        row = rows[0]
        view = _session_view(row)
        with measure_activity("progress.protection"):
            blocker = await live_delete_blocker(db, view.id, view.content_id, view.session_state)
        abandon_count = 0
        if blocker == FAILED_ASR_DELETE_BLOCKER:
            live = await db.get(LiveSession, view.id)
            if live is not None:
                abandon_count = await failed_asr_abandonable_for_delete(db, live)
        quality = summarize(
            view.detected_at, row.get("quality_runs") or [], row.get("quality_gaps") or []
        )
        if (
            quality
            and not quality.incomplete
            and view.recording_state in ("STOPPED", "RECOVERED")
            and not view.recording_validation_state
            and row.get("registered")
            and view.recorded_ms > 0
            and quality.verified_gap_ms <= view.recorded_ms
        ):
            # 仅扣除已与登记视频求交的双轨 PTS 空洞。停录间隔本就不在已录时长中。
            quality.video_without_gaps_ms = view.recorded_ms - quality.verified_gap_ms
        needs_progress = view.ended_at is not None and view.session_state in (
            "FINALIZING",
            "CLOSED",
        )
        closed = needs_progress and view.session_state == "CLOSED"
        cached = await completed.read(db, session_id, view.content_id) if closed else None
        progress = media = None
        tasks: list[tuple[str, str, UUID]]
        processing: ProcessingSnapshot | None
        if cached is not None:
            health, tasks = cached.stages, []
            processing, progress = cached.results, cached.analysis
            view.ai_state = "SUCCESS"
        else:
            states: dict[UUID, tuple[int, str]] = {}
            with measure_activity("progress.stages"):
                health, tasks = await stage_overview(
                    db,
                    view.content_id,
                    summary_states=states if needs_progress else None,
                    detailed=include_processing,
                    bundle_completed=closed,
                )
            view.ai_state = document_state([state for _, state, _ in tasks])
            complete = (
                closed
                and sum(h.counts.completed for h in health if h.counts) >= 3000
                and view.ai_state == "SUCCESS"
                and all(state in ("SUCCESS", "CANCELLED") for _, state, _ in tasks)
                and bool(health)
                and all(
                    h.counts and not h.counts.cancelled and not h.issues and h.state == "SUCCESS"
                    for h in health
                )
            )
            processing = ProcessingSnapshot() if include_processing or complete else None
            if needs_progress or processing is not None:
                snapshot = (
                    SummarySnapshot(session_id, view.content_id, transaction, states)
                    if transaction is not None
                    else None
                )
                with measure_activity("progress.coverage"):
                    media = await read_progress(
                        db,
                        session_id,
                        view.content_id,
                        snapshot=snapshot,
                        processing=processing,
                        media_only=not needs_progress,
                    )
                if needs_progress:
                    progress = media
            if complete and processing and progress and progress.summary_state == "READY":
                await completed.save(
                    db, session_id, view.content_id, Completed(health, progress, processing)
                )
        return SessionDetail(
            **view.model_dump(),
            processing=processing,
            processing_media=media if not needs_progress else None,
            stage_health=health,
            task_groups=_task_groups(tasks),
            delete_blocker=blocker,
            failed_asr_abandon_count=abandon_count,
            recording_quality=quality,
            recording_sampled_at=row.get("sampled"),
            recording_lease_valid=(
                row.get("expires_at") is not None and row["expires_at"] > row["sampled"]
            )
            if row.get("run_id") and not row.get("run_ended") and row.get("sampled")
            else None,
            recording_cleanup_blocks=cleanup_blocks(row, blocker, row.get("quality_runs") or []),
            recording_reclaimed_bytes=row.get("released_bytes")
            if type(row.get("released_bytes")) is int and row["released_bytes"] >= 0
            else None,
            recording_runs=[
                trace for run in row.get("quality_runs") or [] if (trace := run_trace(run))
            ],
            poll_last_success_at=row.get("poll_last_success_at"),
            poll_next_at=row.get("poll_next_at"),
            analysis_progress=progress,
        )

    mount_documents(router, database)
    return router
