from datetime import UTC, datetime, timedelta
from uuid import uuid4

from finintel.db.models import Task, TaskAttempt, TranscriptSegment
from finintel.runtime.api import _attempt_dto
from finintel.runtime.task_context import playback_start_ms, result_summary, task_scope


def test_asr_scope_uses_registered_audio_bounds() -> None:
    task = Task(
        kind="live_segment.asr",
        input_manifest={
            "semantic_inputs": {
                "sequence_no": 12,
                "audio": {"start_ms": 1440000, "sample_count": 16000},
                "private_value": "never exposed",
            }
        },
    )
    assert task_scope(task) == "音频分片 #12 · 00:24:00–00:24:01"
    assert playback_start_ms(task, None) == 1440000
    task.input_manifest = {"semantic_inputs": {"sequence_no": -1}}
    assert task_scope(task) is None
    assert playback_start_ms(task, None) is None


def test_correction_scope_checks_content_and_reports_actual_edits() -> None:
    content = uuid4()
    task = Task(
        kind="live_segment.correct",
        content_id=content,
        input_manifest={},
        result_manifest={"accepted_edits": 0},
    )
    segment = TranscriptSegment(
        content_id=content, part_no=2, sequence_no=18, start_ms=1000, end_ms=2500
    )
    assert task_scope(task, segment) == "第 2 段 · 分片 #18 · 00:00:01–00:00:02.500"
    assert playback_start_ms(task, segment) == 1000
    segment.content_id = uuid4()
    assert playback_start_ms(task, segment) is None
    assert task_scope(task, segment) is None
    assert result_summary(task) == "采纳 0 处校对修改"
    task.result_manifest = {"accepted_edits": "0"}
    assert result_summary(task) is None


def test_attempt_duration_needs_ordered_recorded_timestamps() -> None:
    start = datetime(2026, 12, 20, 23, 59, 59, tzinfo=UTC)
    attempt = TaskAttempt(id=uuid4(), attempt_no=1, state="SUCCEEDED", started_at=start)
    assert _attempt_dto(attempt).duration_ms is None
    attempt.ended_at = start + timedelta(milliseconds=10043)
    assert _attempt_dto(attempt).duration_ms == 10043
    attempt.ended_at = start - timedelta(seconds=1)
    assert _attempt_dto(attempt).duration_ms is None
