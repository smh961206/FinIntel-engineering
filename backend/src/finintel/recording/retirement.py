"""按 ADR-098 创建的目录清单判定音频、封存与业务任务的处理范围。"""

from uuid import UUID

from sqlalchemy import ColumnElement, String, Text, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, RecordingLease, RecordingRun, Setting

LIVE_DELETE_PREFIX = "history.deleted.live."
DIRECTORIES = "recording_run_directories"


def valid_delete_plan() -> ColumnElement[bool]:
    """清理器与所有读取端共用严格 JSON 类型和规范目录名校验。"""
    directories = Setting.value[DIRECTORIES]
    invalid = '$[*] ? (@.type() != "string" || !(@ like_regex "^[0-9a-f]{32}$"))'
    return and_(
        func.jsonb_typeof(Setting.value["delete_recording_files"]) == "boolean",
        Setting.value["delete_recording_files"].astext == "true",
        func.jsonb_typeof(directories) == "array",
        ~func.jsonb_path_exists(directories, cast(cast(invalid, Text), JSONPATH)),
    )


def recording_files_retired() -> ColumnElement[bool]:
    """只认删除时冻结的本场目录。接回后同场的新录制仍须复核。"""
    run_hex = func.replace(cast(RecordingRun.id, Text), "-", "")
    plan = (
        select(Setting.id)
        .where(
            Setting.key == LIVE_DELETE_PREFIX + cast(RecordingRun.session_id, Text),
            valid_delete_plan(),
            Setting.value[DIRECTORIES].bool_op("?")(run_hex),
        )
        .correlate(RecordingRun)
    )
    return and_(RecordingRun.ended_at.is_not(None), plan.exists())


def session_processing_blocked() -> ColumnElement[bool]:
    """结束场次只剩已删除的运行时不再派发。旧版纯隐藏标记不改变处理范围。"""
    runs = (
        select(RecordingRun.id)
        .where(RecordingRun.session_id == LiveSession.id)
        .correlate(LiveSession)
    )
    empty_plan = (
        select(Setting.id)
        .where(
            Setting.key == LIVE_DELETE_PREFIX + cast(LiveSession.id, Text),
            valid_delete_plan(),
            Setting.value[DIRECTORIES].astext == "[]",
        )
        .correlate(LiveSession)
    )
    return and_(
        LiveSession.ended_at.is_not(None),
        or_(runs.exists(), empty_plan.exists()),
        ~runs.where(~recording_files_retired()).exists(),
    )


async def recording_is_retired(db: AsyncSession, run_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(RecordingRun.id).where(RecordingRun.id == run_id, recording_files_retired())
        )
    )


async def lock_retained_run(db: AsyncSession, run_id: UUID) -> RecordingRun | None:
    """与历史删除按同一顺序加锁。等锁后用新的语句快照复查已提交的计划。"""
    sid = select(RecordingRun.session_id).where(RecordingRun.id == run_id).scalar_subquery()
    # NO KEY UPDATE 排斥删除，同时允许录制收尾写缺口时的外键 KEY SHARE。
    if (
        await db.scalar(
            select(LiveSession.id).where(LiveSession.id == sid).with_for_update(key_share=True)
        )
        is None
    ):
        return None
    return await db.scalar(
        select(RecordingRun)
        .where(RecordingRun.id == run_id, ~recording_files_retired())
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def lock_processable_session(db: AsyncSession, content_id: UUID) -> bool:
    """在写入任务前与删除串行。非直播内容沿用原路由。"""
    sid = await db.scalar(
        select(LiveSession.id)
        .where(LiveSession.content_id == content_id)
        .with_for_update(key_share=True)
    )
    if sid is None:
        return True
    return not await processing_blocked(db, sid)


async def session_has_retired_recording(db: AsyncSession, session_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(RecordingRun.id)
            .where(RecordingRun.session_id == session_id, recording_files_retired())
            .limit(1)
        )
    )


async def processing_blocked(db: AsyncSession, session_id: UUID) -> bool:
    return bool(
        await db.scalar(
            select(LiveSession.id).where(LiveSession.id == session_id, session_processing_blocked())
        )
    )


def dispatchable(real_sessions: tuple[UUID, ...] = ()) -> ColumnElement[bool]:
    """过期运行须先完成异常对账。正常录制时只消费当前租约下已提交的前缀。"""
    active = (
        select(RecordingLease.id)
        .where(
            RecordingLease.session_id == RecordingRun.session_id,
            RecordingLease.owner_id == cast(RecordingRun.id, String),
            RecordingLease.fence == RecordingRun.fence,
            RecordingLease.expires_at > func.clock_timestamp(),
        )
        .correlate(RecordingRun)
        .exists()
    )
    source = (
        and_(
            RecordingRun.session_id.in_(real_sessions),
            RecordingRun.process_info["continuous"].as_boolean().is_(True),
            RecordingRun.process_info["synthetic"].as_boolean().is_not(True),
        )
        if real_sessions
        else RecordingRun.process_info["synthetic"].as_boolean().is_(True)
    )
    terminal = ("INTERRUPTED", "STOPPED") if real_sessions else ("INTERRUPTED", "RECONNECT_WAIT")
    return and_(
        source,
        or_(
            and_(RecordingRun.state == "RECORDING", RecordingRun.ended_at.is_(None), active),
            and_(
                RecordingRun.state.in_(terminal),
                RecordingRun.ended_at.is_not(None),
                ~recording_files_retired(),
            ),
        ),
    )
