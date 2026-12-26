"""正式总结、离线部分报告和进度诊断共用的收尾条件。"""

from uuid import UUID

from sqlalchemy import Select, SQLColumnExpression, or_, select

from finintel.db.models import RecordingRun, Task
from finintel.live_health import blocks_text_closeout
from finintel.recording.audio_status import confirmed_audio_clause
from finintel.recording.retirement import recording_files_retired


def pending_archive(session: UUID | SQLColumnExpression[UUID]) -> Select[UUID]:
    return (
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session,
            ~recording_files_retired(),
            or_(
                RecordingRun.ended_at.is_(None),
                RecordingRun.state.not_in(("RECONNECT_WAIT", "INTERRUPTED", "FAILED", "STOPPED")),
                RecordingRun.process_info["deferred_archive"].astext.is_not(None),
            ),
        )
        .limit(1)
    )


def pending_audio(session: UUID | SQLColumnExpression[UUID]) -> Select[UUID]:
    info = RecordingRun.process_info
    return (
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session,
            RecordingRun.ended_at.is_not(None),
            ~recording_files_retired(),
            info["audio_batches"].as_integer() > 0,
            ~confirmed_audio_clause(),
        )
        .limit(1)
    )


def pending_text(
    content: UUID | SQLColumnExpression[UUID], *, frozen: bool = False
) -> Select[UUID]:
    # 首次调度仍等分段收尾。已冻结的报告只消费原稿和校对版本，
    # PT-026 只写独立的阅读断点，不会改变逐字稿、引用或媒体覆盖。
    kinds: tuple[str, ...] = ("live_segment.asr", "live_segment.correct")
    if not frozen:
        kinds += ("transcript.reading_layout",)
    # 仅为下播预留而暂停且无在途副作用的任务不能反过来阻塞总结。
    return (
        select(Task.id)
        .where(
            Task.content_id == content,
            Task.kind.in_(kinds),
            blocks_text_closeout(),
        )
        .limit(1)
    )
