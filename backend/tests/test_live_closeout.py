import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.db.models import LiveSession, RecordingRun, Task, TaskAttempt
from finintel.recording.flv_continuity import FlvClockRegression, FlvContinuity
from finintel.recording.timeout_tail import timed_out
from finintel.runtime.recovery import correction_effect
from finintel.timeline.partial_report import WAIT
from finintel.timeline.progress import LiveAnalysisProgress, closeout_wait
from test_flv_continuity import tag


def test_no_resend_with_prior_run_or_uncertainty() -> None:
    task = Task(result_manifest={})
    attempt = TaskAttempt(error={})
    assert correction_effect(task, attempt, False) == "not_sent"
    assert correction_effect(task, attempt, True) == "unknown"
    task.result_manifest = {"failure": {"side_effect_state": "submitted"}}
    assert correction_effect(task, attempt, False) == "unknown"


def test_finalize_timeout_only() -> None:
    run = RecordingRun(
        state="INTERRUPTED",
        ended_at=datetime.now(UTC),
        process_info=dict(
            continuous=True,
            synthetic=False,
            stop_error_stage="FINALIZE",
            stop_error_type="TimeoutExpired",
            input_capture={"closed": True},
        ),
    )
    assert timed_out(run)
    for key, value in [
        ("manual_stop", True),
        ("stop_error_stage", "OPEN"),
        ("input_capture", None),
        ("synthetic", True),
    ]:
        original = run.process_info.copy()
        run.process_info[key] = value
        assert not timed_out(run)
        run.process_info = original


def test_regression_stops_before_bad_track() -> None:
    stream = FlvContinuity()
    stream.accept(tag(8, 100, b"\xaf\x01sound"), now=1.0)
    stream.begin(resumed=True, now=1.0)
    stream.accept(tag(9, 200, b"\x17\x01\0\0\0frame"), now=1.0)
    with pytest.raises(FlvClockRegression):
        stream.accept(tag(8, 170, b"\xaf\x01sound"), now=1.0)
    assert stream.last_by_track["audio"] == 100


def test_stale_correction_link() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    tid = uuid4()
    blocked.first.return_value = (tid, "live_segment.correct", None, {"semantic_inputs": {}})
    db.execute.side_effect = [clock, blocked]
    view = LiveAnalysisProgress(
        audio_bps=None, transcript_bps=None, correction_bps=None, timeline_bps=None
    )
    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))
    assert view.task_id == tid
    assert "校对任务租约已过期" in view.summary_message


def test_stale_final_timeline_link_uses_business_stage_name() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    tid = uuid4()
    blocked.first.return_value = (
        tid,
        "live.summary",
        None,
        {"semantic_inputs": {"code": "PT-004"}},
    )
    db.execute.side_effect = [clock, blocked]
    view = LiveAnalysisProgress(
        audio_bps=None, transcript_bps=None, correction_bps=None, timeline_bps=None
    )
    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))
    assert view.task_id == tid
    assert "最终时间轴任务租约已过期" in view.summary_message


def test_closeout_waits_for_audio_dispatch() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    blocked.first.return_value = None
    db.execute.side_effect = [clock, blocked]
    db.scalar.side_effect = [None, uuid4()]
    view = LiveAnalysisProgress(
        audio_bps=None, transcript_bps=None, correction_bps=None, timeline_bps=None
    )
    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))
    assert view.summary_state == "WAITING"
    assert view.summary_message == "关场后音频仍在登记或核验，完成后再生成整场总结。"


def test_closeout_exposes_missing_transcript_instead_of_waiting_forever() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    blocked.first.return_value = None
    db.execute.side_effect = [clock, blocked]
    # 无尾片封存、无未派发音频、无未结束的文字任务。
    db.scalar.side_effect = [None, None, None]
    view = LiveAnalysisProgress(
        audio_bps=3928,
        transcript_bps=0,
        correction_bps=None,
        timeline_bps=None,
        summary_state="WAITING",
    )

    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))

    assert view.summary_state == "UNAVAILABLE"
    assert view.task_id is None
    assert "未形成可用逐字稿" in view.summary_message
    assert "未生成最终时间轴和整场总结" in view.summary_message


def test_closeout_keeps_waiting_while_text_tasks_can_still_advance() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    blocked.first.return_value = None
    db.execute.side_effect = [clock, blocked]
    db.scalar.side_effect = [None, None, uuid4()]
    view = LiveAnalysisProgress(
        audio_bps=3928,
        transcript_bps=0,
        correction_bps=None,
        timeline_bps=None,
        summary_state="WAITING",
    )

    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))

    assert view.summary_state == "WAITING"
    assert "正在等待直播转写" in view.summary_message


def test_closeout_prepares_summary_after_usable_text_finishes() -> None:
    db = AsyncMock()
    now = datetime.now(UTC)
    db.get.return_value = LiveSession(ended_at=now - WAIT)
    clock, blocked = MagicMock(), MagicMock()
    clock.scalar_one.return_value = now
    blocked.first.return_value = None
    db.execute.side_effect = [clock, blocked]
    db.scalar.side_effect = [None, None, None]
    view = LiveAnalysisProgress(
        audio_bps=9999,
        transcript_bps=8000,
        correction_bps=8000,
        timeline_bps=None,
        summary_state="WAITING",
    )

    asyncio.run(closeout_wait(db, uuid4(), uuid4(), view))

    assert view.summary_state == "WAITING"
    assert view.summary_message == "关场文字处理已结束，正在准备最终时间轴和整场总结。"


def test_reuse_checks_versions_and_ignores_own_reservation() -> None:
    from unittest.mock import patch

    from finintel.timeline.page_recovery import reusable_pages

    stack, frozen = MagicMock(), MagicMock()
    db = AsyncMock()
    line = MagicMock(raw_version_id=uuid4(), corrected_version_id=None)
    frozen.digest = "new"
    frozen.rebuild.versions = []
    route = stack.providers.registration_for_role.return_value
    route.provider_config_id = str(uuid4())
    task = MagicMock(
        state="SUCCESS", input_manifest={"semantic_inputs": {"digest": "old", "page": 0}}
    )
    run = MagicMock(
        id=uuid4(),
        provider_config_id=route.provider_config_id,
        state="VALIDATED",
        agent_kind="PT-004",
        model_snapshot={
            "config_version": route.config_version,
            "model_id": route.model_id,
            "runtime_revision": route.runtime_revision,
        },
        input_manifest={"input_version_ids": [str(line.raw_version_id)], "prompt_version_ids": []},
    )
    task.result_manifest = {"output": {}, "run_id": str(run.id)}
    active = MagicMock(input_manifest={"semantic_inputs": {"digest": "new"}})
    db.execute.return_value = [
        (active, MagicMock(), "reserved", None),
        (task, run, "settled", "reported"),
    ]
    with (
        patch("finintel.timeline.page_recovery.windows", return_value=((line,),)),
        patch("finintel.timeline.page_recovery.validate_page") as validate,
    ):
        assert asyncio.run(reusable_pages(db, stack, frozen)) == {0: task.result_manifest}
        validate.assert_called_once()
        line.corrected_version_id = uuid4()
        assert not asyncio.run(reusable_pages(db, stack, frozen))
        db.execute.return_value = [(task, run, "unknown", None)]
        with pytest.raises(ValueError, match="核实结算"):
            asyncio.run(reusable_pages(db, stack, frozen))
