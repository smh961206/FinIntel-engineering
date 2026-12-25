"""在不连接平台、数据库或供应商的情况下验证同场任务顺序。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import Content, LiveSession
from finintel.runtime.service import TaskRuntime
from finintel.runtime.states import TaskState
from finintel.transcription import reading_layout_jobs as jobs
from finintel.transcription.reading_layout import SourceLine, input_digest
from finintel.transcription.real_correction import corrections_pending, task_id


def fragment(seq: int, text: str = "原稿。") -> SourceLine:
    return SourceLine(
        id=uuid4(),
        part_no=1,
        sequence_no=seq,
        start_ms=seq * 30000,
        end_ms=(seq + 1) * 30000,
        precision="SEGMENT",
        raw_version_id=uuid4(),
        corrected_version_id=None,
        anchor_id=uuid4(),
        text=text,
    )


@pytest.mark.parametrize("state", list(TaskState))
def test_neighbor_waits_even_when_last_slot_is_taken(state: TaskState) -> None:
    db = Mock(spec=AsyncSession)
    neighbor = fragment(6)
    db.execute.return_value = [(task_id(neighbor.raw_version_id), state)]
    pending = asyncio.run(corrections_pending(db, uuid4(), (neighbor,), can_schedule=False))
    # SUCCESS 与读到旧原稿交错时须重读，不能直接使用旧版本。
    assert pending == (
        state not in {TaskState.FAILED, TaskState.CANCELLED, TaskState.PARTIAL_SUCCESS}
    )
    db.scalar.assert_not_awaited()


def test_unscheduled_requires_matching_asr_and_capacity() -> None:
    db = Mock(spec=AsyncSession)
    db.execute.return_value = []
    db.scalar.side_effect = [None, uuid4()]
    content = uuid4()
    raw = fragment(1)
    assert not asyncio.run(corrections_pending(db, content, (raw,), can_schedule=False))
    assert not asyncio.run(corrections_pending(db, content, (raw,), can_schedule=True))
    assert asyncio.run(corrections_pending(db, content, (raw,), can_schedule=True))
    assert db.scalar.await_count == 2


@pytest.mark.parametrize("pair", ["same", "other", "disabled"])
def test_window_before_and_after_correction(pair: str) -> None:
    session, content = uuid4(), uuid4()
    live = SimpleNamespace(id=session, content_id=content, ended_at=None)
    db = Mock(spec=AsyncSession)
    db.get.side_effect = lambda model, key: {
        LiveSession: live,
        Content: SimpleNamespace(archived_at=None, merged_into_id=None),
    }.get(model)
    db.scalar.return_value = None
    runtime = Mock(spec=TaskRuntime)
    runtime.database = MagicMock()
    runtime.database.session.return_value.__aenter__.return_value = db
    pilot = ReadingLayoutPilot(session_id=session, limit_cny=Decimal(1), max_calls=2)
    correction = (
        None
        if pair == "disabled"
        else CorrectionPilot(
            session_id=session if pair == "same" else uuid4(), limit_cny=Decimal(1), max_calls=1
        )
    )
    first = fragment(0).model_copy(update={"corrected_version_id": uuid4()})
    following = fragment(6)
    corrected = following.model_copy(update={"corrected_version_id": uuid4(), "text": "校对稿。"})
    page = Mock()
    page.all.return_value = [(first.id, 1, 0)]
    settled = Mock()
    settled.all.return_value = []
    db.execute.side_effect = (
        [
            page,
            page,
            [(task_id(following.raw_version_id), "WAITING_BUDGET")],
            page,
            page,
            page,
            settled,
        ]
        if pair == "same"
        else [page, page]
    )
    with (
        patch.object(
            jobs,
            "read_window",
            side_effect=[
                (first,),
                (first, fragment(2, " "), following),
                (first, corrected),
                (first,),
            ],
        ) as read,
        patch.object(jobs, "prompt_versions", return_value=(uuid4(), uuid4(), uuid4())),
        patch.object(jobs, "remaining_corrections", return_value=0) as remaining,
    ):

        def scan() -> None:
            asyncio.run(jobs.scan_reading_layouts(runtime, pilot, None, correction=correction))

        scan()
        runtime.create_task.assert_not_awaited()
        scan()
        if pair != "same":
            remaining.assert_not_awaited()
            runtime.create_task.assert_awaited_once()
            return
        runtime.create_task.assert_not_awaited()
        scan()
        runtime.create_task.assert_awaited_once()
        draft = runtime.create_task.await_args.args[0]
        assert draft.semantic_inputs["digest"] == input_digest((first, corrected))
        assert draft.external_side_effects
        assert draft.content_id == content
        assert read.await_count == 3
        live.ended_at = datetime.now(UTC)
        scan()
        assert runtime.create_task.await_count == 2
        assert runtime.create_task.await_args.args[0].semantic_inputs["digest"] == input_digest(
            (first,)
        )


@pytest.mark.parametrize("with_seed", [True, False])
def test_maintenance_pairs_only_active_scanners(with_seed: bool) -> None:
    from pathlib import Path

    from finintel import live_maintenance as maintenance
    from finintel.ai.providers import ProviderRegistry

    async def run() -> None:
        runtime = Mock(spec=TaskRuntime)
        session = uuid4()
        layout = ReadingLayoutPilot(session_id=session, limit_cny=Decimal(1), max_calls=1)
        correction = CorrectionPilot(session_id=session, limit_cny=Decimal(1), max_calls=1)
        scanned = asyncio.Event()

        async def once(
            name: str, scan: maintenance.Page, *, interval: float, wake: asyncio.Event | None = None
        ) -> None:
            if name == "reading-layout":
                assert wake is None
                await scan(None)
                scanned.set()

        with (
            patch.object(maintenance, "_poll", side_effect=once),
            patch.object(maintenance, "load_seed", return_value=()),
            patch.object(maintenance, "scan_reading_layouts") as reading,
        ):
            async with maintenance.live_maintenance(
                runtime,
                Mock(spec=ProviderRegistry),
                Path("."),
                correction_pilot=correction,
                reading_layout_pilot=layout,
                correction_seed_path=Path("fixture") if with_seed else None,
            ):
                await asyncio.wait_for(scanned.wait(), timeout=2)
            reading.assert_awaited_once_with(
                runtime,
                layout,
                None,
                correction=correction if with_seed else None,
                completed_manifests=None,
            )

    asyncio.run(run())


def test_next_text_scope_waits_for_verified_account_and_does_not_follow_archived() -> None:
    from finintel.config.models import ASRNextLive
    from finintel.transcription.pilot import bind_text_pilot

    db = Mock(spec=AsyncSession)
    scope = ASRNextLive(
        creator_id=uuid4(),
        creator_name="离线测试",
        account_id=uuid4(),
        platform="bilibili",
        room_id="123",
        armed_after=datetime.now(UTC),
        limit_cny=Decimal(1),
    )
    pilot = CorrectionPilot(session_id="next_live", limit_cny=Decimal("0.2"), max_calls=3)
    reading = ReadingLayoutPilot(session_id="next_live", limit_cny=Decimal("0.1"), max_calls=1)
    with pytest.raises(ValueError, match="缺少下一场"):
        asyncio.run(bind_text_pilot(db, pilot, None))
    live = LiveSession(id=uuid4())
    db.scalar.side_effect = [None, live, scope.account_id, live, scope.account_id, live, None]
    assert asyncio.run(bind_text_pilot(db, pilot, scope)) is None
    correction = asyncio.run(bind_text_pilot(db, pilot, scope))
    layout = asyncio.run(bind_text_pilot(db, reading, scope))
    assert correction is not None
    assert layout is not None
    assert correction.session_id == layout.session_id == live.id
    assert correction.limit_cny == pilot.limit_cny
    assert layout.max_calls == reading.max_calls
    assert pilot.session_id == "next_live"
    assert asyncio.run(bind_text_pilot(db, reading, scope)) is None


def test_tail_waits_for_latest_manifest_after_restart_and_outstanding_asr() -> None:
    from finintel.db.models import RecordingRun

    db = Mock(spec=AsyncSession)
    live = LiveSession(id=uuid4(), content_id=uuid4())
    run = RecordingRun(
        id=uuid4(),
        ended_at=datetime.now(UTC),
        process_info={"audio_batches": 2, "manifest_sha256": "final"},
    )
    db.scalars.return_value = [run]
    db.scalar.side_effect = [uuid4(), None]
    assert not asyncio.run(jobs.audio_drained(db, live, {}))
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "rolling"}))
    db.scalar.assert_not_awaited()
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    assert asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    run.process_info["deferred_archive"] = True
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
