"""正式总结、离线部分报告和进度诊断共用的收尾条件。"""

from uuid import UUID

from sqlalchemy import Select, SQLColumnExpression, and_, func, or_, select

from finintel.db.models import RecordingRun, Task
from finintel.live_health import unfinished_text_task_clause
from finintel.recording.audio_status import recording_files_retired


def pending_archive(session: UUID | SQLColumnExpression[UUID]) -> Select[UUID]:
    return (
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session,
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
            or_(
                info["audio_dispatch_complete"].as_boolean().is_not(True),
                info["manifest_sha256"].astext.is_(None),
                info["manifest_sha256"].astext == "",
                info["audio_dispatch_sha256"].astext.is_distinct_from(
                    info["manifest_sha256"].astext
                ),
            ),
        )
        .limit(1)
    )


def pending_text(content: UUID | SQLColumnExpression[UUID]) -> Select[UUID]:
    # 仅为下播预留而暂停且无在途副作用的任务不能反过来阻塞总结。
    return (
        select(Task.id)
        .where(
            Task.content_id == content,
            Task.kind.in_(
                ("live_segment.asr", "live_segment.correct", "transcript.reading_layout")
            ),
            unfinished_text_task_clause(),
            ~and_(
                Task.state == "WAITING_BUDGET",
                Task.control_reason.is_not_distinct_from("creator_summary_reserve"),
                func.coalesce(Task.result_manifest["side_effect_state"].astext, "").not_in(
                    ("submitted", "unknown")
                ),
            ),
        )
        .limit(1)
    )
