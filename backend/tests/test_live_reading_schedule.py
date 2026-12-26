"""在不连接平台、数据库或供应商的情况下验证同场任务顺序。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel import live_documents
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import AgentOutcomeKind
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import Content, LiveSession
from finintel.db.session import Database
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from finintel.transcription import reading_layout_jobs as jobs
from finintel.transcription.reading_layout import (
    SourceLine,
    candidates,
    document_id,
    input_digest,
    window_boundaries,
)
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


def test_page_checks_each_layout_against_its_own_window() -> None:
    content = uuid4()
    lines = (fragment(5, "继续。"), fragment(6, "换个话题。"))
    versions = {
        document_id(content, 1, window): SimpleNamespace(
            id=uuid4(),
            document_id=document_id(content, 1, window),
            origin="ai",
            input_hash=input_digest(lines),
            payload={
                "simulated": False,
                "annotations": {
                    str(line.id): {
                        "sentence_ends": [len(line.text)],
                        "paragraph_ends": [len(line.text)],
                    }
                },
            },
        )
        for window, line in enumerate(lines)
    }
    database = MagicMock(spec=Database)
    db = Mock(spec=AsyncSession)
    database.session.return_value.__aenter__.return_value = db
    rows = Mock()
    rows.mappings.return_value.all.return_value = [line.model_dump() for line in lines]
    db.scalar.return_value = content
    snapshots = Mock()
    snapshots.mappings.return_value = [line.model_dump() for line in lines]
    db.execute.side_effect = [rows, [], [(v, True) for v in versions.values()], snapshots] * 2
    app, router = FastAPI(), APIRouter()
    live_documents.mount_documents(router, database)
    app.include_router(router)

    async def fetch() -> list[dict[str, object]]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get(f"/contents/{content}/transcript")
            response.raise_for_status()
            return [item["reading_breaks"] for item in response.json()["items"]]

    with (
        patch.object(live_documents, "read_alignment", return_value=[]),
        patch.object(live_documents, "audio_boundaries", return_value=frozenset()),
    ):
        first, second = asyncio.run(fetch())
        assert first["source"] == second["source"] == "model"
        assert first["sentence_ends"] == [3]
        assert second["sentence_ends"] == [5]
        assert first["layout_version_id"] != second["layout_version_id"]
        versions[document_id(content, 1, 0)].input_hash = "stale"
        assert asyncio.run(fetch()) == [None, second]


def test_local_fallback_keeps_paid_identity_but_uses_its_own_task() -> None:
    content, failed = uuid4(), uuid4()
    pilot = ReadingLayoutPilot(session_id=uuid4(), limit_cny=Decimal(1), max_calls=2)
    source = (fragment(5, "未完，"), fragment(6, "下一窗口。"))
    draft = jobs._layout_draft(content, 1, 0, source, (uuid4(), uuid4(), uuid4()), None, pilot)
    assert not draft.external_side_effects
    previous = replace(draft, external_side_effects=True)
    assert draft.idempotency_key() == previous.idempotency_key()
    local = replace(draft, semantic_inputs={**draft.semantic_inputs, "boundary_after": str(failed)})
    assert local.idempotency_key() != previous.idempotency_key()


def test_gap_is_frozen_separately_and_checked_again_before_external_work() -> None:
    content = uuid4()
    prompt_ids = uuid4(), uuid4(), uuid4()
    pilot = ReadingLayoutPilot(session_id=uuid4(), limit_cny=Decimal(1), max_calls=2)
    first = fragment(5, "如果明天。")
    right = fragment(6).model_copy(update={"start_ms": first.end_ms + 10_000})
    source = first, right
    old = jobs._layout_draft(content, 1, 0, source, prompt_ids, None, pilot)
    updated = jobs._layout_draft(content, 1, 0, source, prompt_ids, None, pilot, (5,))
    assert old.external_side_effects
    assert not updated.external_side_effects
    assert "audio_gap_after" not in old.semantic_inputs
    assert updated.semantic_inputs == {**old.semantic_inputs, "audio_gap_after": [5]}
    assert old.idempotency_key() != updated.idempotency_key()
    legacy = jobs.Window.model_validate(old.semantic_inputs)
    assert legacy.model_dump(mode="json") == old.semantic_inputs
    latest = jobs.Window.model_validate(updated.semantic_inputs)
    db = Mock(spec=AsyncSession)
    with patch.object(jobs, "audio_boundaries", return_value=frozenset({(1, 5)})):
        assert not asyncio.run(legacy.matches(db, source))
        assert asyncio.run(latest.matches(db, source))
    with patch.object(jobs, "audio_boundaries", return_value=frozenset()):
        assert asyncio.run(legacy.matches(db, source))
        assert not asyncio.run(latest.matches(db, source))


def test_registered_gap_limits_both_outer_neighbors_even_at_a_clause() -> None:
    first = fragment(5, "如果放量，")
    right = fragment(6).model_copy(update={"start_ms": first.end_ms + 25_000})
    lines = first, right
    assert window_boundaries(lines, frozenset({(2, 5), (1, 4)})) == ()
    frozen = window_boundaries(lines, frozenset({(1, 5)}))
    assert frozen == (5,)
    for window in (0, 1):
        spec = jobs.Window(
            content_id=uuid4(),
            part_no=1,
            window=window,
            digest=input_digest(lines),
            prompt_version_ids=(uuid4(), uuid4(), uuid4()),
            audio_gap_after=frozen,
        )
        options = candidates(lines, window, spec.audio_gap_after)
        payload = jobs.build_reading_envelope(lines, options, spec).payload
        assert payload["segments"] == [
            {"sequence_no": 5 + window, "text": lines[window].text, "target": True}
        ]
        if window == 0:
            assert payload["boundary_refs"] == ["s5:5"]
            assert payload["candidates"][0]["required"] is True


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
    db.scalars.return_value = []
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
    first = fragment(0, "原稿。下一句。").model_copy(update={"corrected_version_id": uuid4()})
    blank = fragment(2, " ")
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
                (first, blank, following),
                (first, corrected),
                (first,),
            ],
        ) as read,
        patch.object(jobs, "prompt_versions", return_value=(uuid4(), uuid4(), uuid4())),
        patch.object(jobs, "audio_boundaries", return_value=frozenset()),
        patch.object(jobs, "remaining_corrections", return_value=0) as remaining,
    ):

        def scan() -> None:
            asyncio.run(jobs.scan_reading_layouts(runtime, pilot, None, correction=correction))

        scan()
        runtime.create_task.assert_not_awaited()
        scan()
        db.scalars.assert_awaited_once()
        pending = db.scalars.await_args.args[0]
        dialect: type[Dialect] = postgresql.dialect
        sql = str(pending.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
        assert "usage_reservations.state IN ('reserved', 'submitted', 'unknown')" in sql
        assert "task_attempts.task_id = finintel.tasks.id" in sql
        assert "tasks.idempotency_key != layout_candidates.draft_key" in sql
        assert str(document_id(content, 1, 0)) in sql
        assert input_digest((first, blank, following)) in sql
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


def test_closed_window_requires_settlement_for_every_round_of_the_same_run() -> None:
    db = Mock(spec=AsyncSession)
    db.execute.return_value = Mock()
    draft = Mock(spec=TaskDraft)
    draft.content_id = uuid4()
    draft.idempotency_key.return_value = "fixture"
    task_id, run_id = uuid4(), uuid4()
    receipt = {
        "idempotency_key": draft.idempotency_key(),
        "task_id": task_id,
        "control_reason": "READING_LAYOUT_FAILED",
        "effect": "confirmed",
        "agent_kind": jobs.PROMPT,
        "run_state": "FAILED",
        "run_id": run_id,
        "reservation_state": "settled",
        "reservation_id": uuid4(),
        "quality": "reported",
        "real_spend": True,
    }
    repair = {**receipt, "reservation_id": uuid4(), "quality": "reconciled"}

    def resolve(*rows: dict[str, object]) -> object:
        db.execute.return_value.all.return_value = [SimpleNamespace(**row) for row in rows]
        return asyncio.run(jobs.settled_layout_failure(db, draft))

    assert resolve(receipt) == task_id
    query = db.execute.await_args.args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "tasks.idempotency_key IN ('fixture')" in sql
    assert "READING_LAYOUT_FAILED" in sql
    assert "READING_LAYOUT_INVALID" in sql
    assert "LEFT OUTER JOIN finintel.usage_ledger" in sql
    assert resolve(receipt, repair) == task_id
    # 同页其他窗口的未决费用不应混入本窗口的回执。
    other = {
        **repair,
        "idempotency_key": "other",
        "task_id": uuid4(),
        "run_id": uuid4(),
        "reservation_state": "unknown",
        "quality": None,
    }
    db.execute.return_value.all.return_value = [SimpleNamespace(**r) for r in (receipt, other)]
    page = asyncio.run(jobs._layout_failures(db, draft.content_id, ["fixture", "other"]))
    assert page == {"fixture": task_id}
    # 已结算的第一轮输出未通过，第二轮申请没有获批，不能再从头重试。
    budget = {**receipt, "run_state": "WAITING_BUDGET"}
    assert resolve(budget) == task_id
    assert resolve(budget, {**repair, "run_state": "WAITING_BUDGET"}) is None
    assert resolve({**budget, "reservation_state": "unknown"}) is None
    assert resolve({**budget, "effect": "unknown"}) is None
    legacy_budget = {**budget, "control_reason": "READING_PRIOR_USAGE", "effect": "unknown"}
    assert resolve(legacy_budget) == task_id
    assert resolve({**legacy_budget, "run_state": "FAILED"}) is None
    assert resolve({**legacy_budget, "quality": "estimated"}) is None
    assert (
        resolve({**receipt, "control_reason": "READING_LAYOUT_INVALID", "run_state": "VALIDATED"})
        == task_id
    )
    assert resolve() is None
    assert resolve(receipt, receipt) is None
    assert resolve({**receipt, "effect": "unknown"}) is None
    assert resolve({**receipt, "run_state": "PARTIAL"}) is None
    assert resolve({**receipt, "run_state": "UNKNOWN_EXTERNAL"}) is None
    assert resolve(receipt, repair, {**repair, "reservation_id": uuid4()}) is None
    for patch_row in (
        {"reservation_state": "unknown"},
        {"reservation_state": "submitted"},
        {"quality": None},
        {"quality": "estimated"},
        {"real_spend": False},
        {"run_id": uuid4()},
        {"agent_kind": "PT-025"},
    ):
        assert resolve(receipt, {**repair, **patch_row}) is None


@pytest.mark.parametrize("first_call_settled", [False, True])
def test_wait_for_budget_only_before_first_reading_call(first_call_settled: bool) -> None:
    content = uuid4()
    lines = (fragment(0, "先说第一点。再说第二点。"),)
    pilot = ReadingLayoutPilot(session_id=uuid4(), limit_cny=Decimal(1), max_calls=1)
    draft = jobs._layout_draft(content, 1, 0, lines, (uuid4(), uuid4(), uuid4()), None, pilot)
    ctx = MagicMock()
    ctx.task_kind = jobs.KIND
    ctx.manifest = draft.manifest()
    ctx.runtime.get_task = AsyncMock(
        return_value=SimpleNamespace(task=SimpleNamespace(content_id=content, result_manifest={}))
    )
    ctx.runtime.record_side_effect_state = AsyncMock()
    db = Mock(spec=AsyncSession)
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = []
    agent = MagicMock()
    agent.database.session.return_value.__aenter__.return_value = db
    agent.providers.registration_for_role.return_value.provider = Mock(
        spec=DeepSeekCorrectionProvider
    )
    agent.prompts.historical_snapshot = AsyncMock()
    agent.run = AsyncMock(
        return_value=SimpleNamespace(
            kind=AgentOutcomeKind.WAITING_BUDGET,
            reason="reading_pilot_limit",
            trace=SimpleNamespace(
                reservation_ids=(uuid4(),) if first_call_settled else (),
                cost_unknown=False,
            ),
        )
    )
    handler = jobs.ReadingLayoutHandler(agent, pilot)
    with (
        patch.object(jobs, "_authorize"),
        patch.object(jobs, "read_window", return_value=lines),
        patch.object(jobs, "audio_boundaries", return_value=frozenset()),
    ):
        if first_call_settled:
            with pytest.raises(WorkerExecutionError) as failure:
                asyncio.run(handler.execute(ctx))
            assert failure.value.code == "READING_LAYOUT_FAILED"
            assert failure.value.side_effect_state == "confirmed"
            assert not failure.value.retryable
            ctx.runtime.record_side_effect_state.assert_awaited_once_with(ctx.claim, "confirmed")
        else:
            result = asyncio.run(handler.execute(ctx))
            assert result.state == TaskState.WAITING_BUDGET
            ctx.runtime.record_side_effect_state.assert_not_awaited()
    agent.run.assert_awaited_once()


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


def test_no_runs_and_all_runs_deleted_are_distinct_for_closeout() -> None:
    from finintel.db.models import RecordingRun

    db = Mock(spec=AsyncSession)
    live = LiveSession(id=uuid4(), content_id=uuid4())
    db.scalar.return_value = None
    db.execute.return_value = []
    assert asyncio.run(jobs.audio_drained(db, live, {}))
    db.execute.return_value = [(RecordingRun(id=uuid4(), ended_at=datetime.now(UTC)), True)]
    assert not asyncio.run(jobs.audio_drained(db, live, {}))


def test_tail_waits_for_latest_manifest_after_restart_and_outstanding_asr() -> None:
    from finintel.db.models import RecordingRun

    db = Mock(spec=AsyncSession)
    live = LiveSession(id=uuid4(), content_id=uuid4())
    run = RecordingRun(
        id=uuid4(),
        ended_at=datetime.now(UTC),
        process_info={"audio_batches": 2, "manifest_sha256": "final"},
    )
    db.execute.return_value = [(run, False)]
    db.scalar.side_effect = [uuid4(), None]
    assert not asyncio.run(jobs.audio_drained(db, live, {}))
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "rolling"}))
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    run.process_info.update(audio_dispatch_complete=True, audio_dispatch_sha256="rolling")
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    run.process_info["audio_dispatch_sha256"] = "final"
    assert not asyncio.run(jobs.audio_drained(db, live, {}))
    db.scalar.assert_not_awaited()
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    assert asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
    run.process_info["deferred_archive"] = True
    assert not asyncio.run(jobs.audio_drained(db, live, {run.id: "final"}))
