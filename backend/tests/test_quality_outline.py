"""ADR-331。四场时间轴分章与无外呼补救边界。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from finintel.ai.resources import canonical_sha256
from finintel.db.models import Task
from finintel.quality_batch import CONTENT_BY_SESSION
from finintel.timeline import quality_summary as quality
from finintel.timeline import summary_tasks
from finintel.timeline.delta import Entry
from finintel.timeline.quality_outline import BASES, EXCERPT_NOTE, FAILED_PAGE, organize
from finintel.timeline.quality_windows import partition
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, require_readable, summary_view
from finintel.timeline.transcript_final import FrozenInput, ReplayReport
from test_quality_batch import batch
from test_summary_stage_recovery import _chapter, _execution, _fixture, _task


def sample(
    count: int = 51,
) -> tuple[FrozenInput, dict[str, Any], UUID, tuple[Entry, ...], list[Task]]:
    original = _fixture(count)
    sid = UUID("43c0548f-8b9e-49ce-baac-6be31e3c2aa6")
    base = BASES[sid]
    cov = original.coverage.model_copy(
        update={"session_id": sid, "content_id": CONTENT_BY_SESSION[sid]}
    )
    frozen = replace(original, coverage=cov)
    scope = batch()
    scope.update(
        session_id=str(sid),
        prompt_ids=[str(v.id) for v in frozen.summary.versions],
        base_version_id=str(base),
    )
    digest = canonical_sha256(cov.model_dump(mode="json"))
    groups = partition(cov)
    entries = tuple(Entry(uuid4(), "主题", "自述", "closed", group) for group in groups)
    windows = []
    for i, e in enumerate(entries):
        spec = {"quality_batch": scope, "page": i, "pages": len(groups), "coverage_hash": digest}
        item = {
            "state": e.state,
            "heading": e.heading,
            "summary": e.summary,
            "anchor_refs": list(map(str, e.anchors)),
        }
        windows.append(
            Task(
                state="SUCCESS",
                input_manifest={"quality_batch": scope, "semantic_inputs": spec},
                result_manifest={"entry": item},
            )
        )
    return frozen, scope, base, entries, windows


def test_outline_covers_each_anchor_once_and_preserves_excerpts() -> None:
    frozen, _, _, entries, windows = sample()
    cov = frozen.coverage
    windows[0].result_manifest["timeline_warning"] = "QUALITY_WINDOW_EXCERPT"
    outline = organize(cov, uuid4(), entries, windows)
    assert EXCERPT_NOTE in outline.chapters[0]["limitations"]
    assert cov.lines[0].text in outline.chapters[0]["sections"][0]["text"]
    assert [r for ch in outline.chapters for s in ch["sections"] for r in s["anchor_refs"]] == [
        str(line.anchor_id) for line in cov.lines
    ]
    assert all(len(ch["brief_anchor_refs"]) <= 3 for ch in outline.navigation)
    with pytest.raises(ValueError, match="缺窗"):
        organize(cov, uuid4(), entries[:-1], windows)
    with pytest.raises(ValueError, match="不符"):
        organize(cov, uuid4(), entries[::-1], windows)
    windows[0].input_manifest["semantic_inputs"]["coverage_hash"] = "other"
    with pytest.raises(ValueError, match="不符"):
        organize(cov, uuid4(), entries, windows)


def test_outline_rechecks_numbers_and_keeps_source_text() -> None:
    frozen, _, _, entries, windows = sample(3)
    wrong = "收益 987654321 元"
    windows[0].result_manifest["entry"]["summary"] = wrong
    first = replace(entries[0], summary=wrong)
    outline = organize(frozen.coverage, uuid4(), (first,), windows)
    assert EXCERPT_NOTE in outline.chapters[0]["limitations"]
    assert wrong not in str(outline.chapters)


def test_invalid_first_page_cannot_be_reissued_or_imported() -> None:
    frozen, scope, base, entries, windows = sample(3)
    outline = organize(frozen.coverage, uuid4(), entries, windows)
    first = quality._next(frozen, scope, base, [])
    assert first
    bad = _task(first, "FAILED")
    bad.id = FAILED_PAGE
    with pytest.raises(ValueError, match="首单"):
        quality._next(frozen, scope, base, [bad], outline=outline)
    paid = frozenset({bad.idempotency_key})
    plan = quality._next(frozen, scope, base, [bad], outline=outline, settled=paid)
    assert plan
    assert plan.draft.semantic_inputs["request_key"] == "overview:0"
    assert plan.draft.semantic_inputs["unusable_chapter"] == str(bad.id)
    assert plan.leaf_chapters == outline.chapters
    assert plan.draft.external_side_effects
    done = _task(plan, "SUCCESS")
    done.result_manifest = {
        "output": _chapter([str(line.anchor_id) for line in frozen.coverage.lines]),
        "run_ids": [str(uuid4())],
    }
    detail = quality._next(frozen, scope, base, [bad, done], outline=outline, settled=paid)
    assert detail
    assert detail.draft.semantic_inputs["request_key"] == "detail:0"
    with pytest.raises(ValueError, match="冻结输入"):
        quality._next(
            frozen,
            scope,
            base,
            [bad, done],
            outline=replace(outline, version=uuid4()),
            settled=paid,
        )
    bad.id = uuid4()
    with pytest.raises(ValueError, match="冻结输入"):
        quality._next(frozen, scope, base, [bad], outline=outline, settled=paid)


def test_settled_rejection_assembles_readable_chapters_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen, scope, base, entries, windows = sample()
    outline = organize(frozen.coverage, uuid4(), entries, windows)
    initial = quality._next(frozen, scope, base, [], outline=outline)
    assert initial
    failed = _task(initial, "FAILED")
    failed.result_manifest = {"output": {"unsafe": "无效内容不得出现"}}
    with pytest.raises(ValueError, match="未通过"):
        quality._next(frozen, scope, base, [failed], outline=outline)
    paid = frozenset({failed.idempotency_key})
    recovery = quality._next(frozen, scope, base, [failed], outline=outline, settled=paid)
    assert recovery
    assert not recovery.draft.external_side_effects
    task = _task(recovery, "RUNNING")
    stage, run, _ = _execution(recovery, task, failed, monkeypatch)
    publisher = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publisher)
    monkeypatch.setattr(quality, "check_summary_base", AsyncMock(return_value=base))

    async def execute() -> None:
        result = await stage.execute()
        assert result.publish
        await result.publish(AsyncMock(), task)

    asyncio.run(execute())
    run.assert_not_awaited()
    assert publisher.await_args
    report: ReplayReport = publisher.await_args.args[1]
    assert publisher.await_args.args[-1] is None
    assert LOCAL_ASSEMBLY_NOTE in report.limitations
    assert "无效内容不得出现" not in str(report)
    view = summary_view(
        report, session_id=frozen.coverage.session_id, content_id=frozen.coverage.content_id
    )
    require_readable(view.model_copy(update={"simulated": False}))
    assert len(view.citations) == len(frozen.coverage.lines)
    task.state = "FAILED"
    with pytest.raises(ValueError, match="未通过"):
        quality._next(frozen, scope, base, [failed, task], outline=outline, settled=paid)


def test_changed_timeline_blocks_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen, scope, base, _, _ = sample()
    db = AsyncMock()
    db.scalar.return_value = None
    monkeypatch.setattr(
        quality, "current", AsyncMock(return_value=(None, SimpleNamespace(id=base)))
    )
    monkeypatch.setattr(quality, "check_quality_batch", AsyncMock())
    current = AsyncMock(return_value=SimpleNamespace(origin="human", id=uuid4()))
    monkeypatch.setattr(quality, "current_timeline", current)
    with pytest.raises(ValueError, match="时间轴已变化"):
        asyncio.run(
            quality.check_summary_base(
                db, scope, frozen.coverage.content_id, lock=True, timeline=str(uuid4())
            )
        )
    assert current.await_args
    assert current.await_args.kwargs["lock"] is True


def test_last_budget_assembly_rechecks_frozen_quote_and_has_no_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from decimal import Decimal

    from finintel import quality_batch as qb
    from finintel.ai.runtime import _initial_messages

    sid = qb.LAST_SESSION
    frozen, scope, _, entries, windows = sample()
    base = BASES[sid]
    cov = frozen.coverage.model_copy(
        update={"session_id": sid, "content_id": CONTENT_BY_SESSION[sid]}
    )
    scope.update(session_id=str(sid), base_version_id=str(base))
    frozen = replace(frozen, coverage=cov)
    for window in windows:
        spec = window.input_manifest["semantic_inputs"]
        assert isinstance(spec, dict)
        spec["coverage_hash"] = canonical_sha256(cov.model_dump(mode="json"))
    outline = organize(cov, uuid4(), entries, windows)
    plan = quality._next(frozen, scope, base, [], outline=outline)
    assert plan
    task = _task(plan, "RUNNING")
    manifest = task.input_manifest
    manifest["external_side_effects"] = False
    policy = manifest["chat_policy"]
    assert isinstance(policy, dict)
    policy["revision"] = 39
    route = policy["route"]
    for params in (route, *(route.get("profiles") or {}).values()):
        params["max_tokens"] = 8192
    stage, run, ctx = _execution(plan, task, None, monkeypatch)
    node = stage.editions("overview")[0]
    request = asyncio.run(
        replace(plan, node=node).request(stage.handler.stack, ctx, stage.handler.pilot)
    )
    messages = _initial_messages(
        stage.handler.stack.runtime.compiler.compile(plan.snapshot, request.envelope)
    )
    bound = 256 + sum(len(m.content.encode()) + 64 for m in messages)
    reserve = Decimal(2 * bound + 8 * 8192) / 1_000_000
    spent = Decimal("4.999")
    proof = {"spent": str(spent), "reserve": str(reserve), "request_key": "overview:0"}
    manifest["quality_budget_assembly"] = proof
    publisher = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publisher)
    monkeypatch.setattr(quality, "check_summary_base", AsyncMock(return_value=base))
    check = AsyncMock(return_value=Decimal("0"))
    monkeypatch.setattr(qb, "batch_spend", check)

    async def execute() -> None:
        with pytest.raises(ValueError, match="预算依据"):
            await stage.execute()
        check.return_value = spent
        manifest["external_side_effects"] = True
        with pytest.raises(ValueError, match="未发送"):
            await stage.execute()
        manifest["external_side_effects"] = False
        result = await stage.execute()
        assert result.publish
        output = await result.publish(AsyncMock(), task)
        assert output["quality_budget_assembly"] == proof
        assert output["run_ids"] == []
        assert "source_task_id" not in output
        assert "run_id" not in output

    asyncio.run(execute())
    run.assert_not_awaited()
    assert publisher.await_args
    report = publisher.await_args.args[1]
    assert publisher.await_args.args[-1] is None
    assert LOCAL_ASSEMBLY_NOTE in report.limitations
    assert any("剩余额度不足" in text for text in report.limitations)
    view = summary_view(report, session_id=sid, content_id=cov.content_id)
    require_readable(view.model_copy(update={"simulated": False}))
    assert len(view.citations) == len(cov.lines)
