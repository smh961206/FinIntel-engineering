"""ADR-331 单场整场重算，只验证计划、检查点和版本保护，不发起真实调用。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from finintel.quality_batch import validate_batch
from finintel.runtime.errors import TaskSuperseded
from finintel.timeline import quality_summary as quality
from finintel.timeline.summary_tasks import WORKFLOW
from finintel.timeline.transcript_final import FrozenInput
from test_quality_batch import batch
from test_summary_stage_recovery import _chapter, _execution, _fixture, _task


def _sample() -> tuple[FrozenInput, dict[str, Any], UUID]:
    frozen = _fixture(3)
    scope = batch()
    # 已按原分章链交付的 B 站场次仍走原协议，其他四场由 test_quality_outline 覆盖。
    scope["session_id"] = "832deed5-5633-4e7c-8d42-5ab04e4ee6d4"
    scope["prompt_ids"] = [str(v.id) for v in frozen.summary.versions]
    coverage = frozen.coverage.model_copy(update={"session_id": validate_batch(scope)})
    return replace(frozen, coverage=coverage), scope, UUID(scope["base_version_id"])


def test_new_chapters_then_overview_then_detail() -> None:
    frozen, scope, base = _sample()
    plan = quality._next(frozen, scope, base, [])
    assert plan
    assert not plan.chapters
    assert not plan.overview
    assert plan.draft.semantic_inputs["request_key"] == "chapter_page:0"
    assert (
        plan.draft.input_manifest["quality_batch"]
        == scope
        == plan.draft.semantic_inputs["quality_batch"]
    )
    task = _task(plan, "SUCCESS")
    run = str(uuid4())
    output = _chapter([str(line.anchor_id) for line in frozen.coverage.lines])
    step = {"output": output, "digest": frozen.digest, "run_id": run}
    task.result_manifest = {
        "workflows": {WORKFLOW: {"steps": {"chapter_page:0": step}}},
        "run_id": run,
        "run_ids": [run],
        "chapters": [output],
    }
    overview = quality._next(frozen, scope, base, [task])
    assert overview
    assert overview.draft.semantic_inputs["request_key"] == "overview:0"
    assert overview.leaf_chapters == (output,)
    second = _task(overview, "SUCCESS")
    second.result_manifest = {"output": output, "run_ids": [str(uuid4())]}
    detail = quality._next(frozen, scope, base, [task, second])
    assert detail
    assert detail.draft.semantic_inputs["request_key"] == "detail:0"
    assert detail.overview == output
    last = _task(detail, "SUCCESS")
    last.result_manifest = {"result_version_ids": [str(uuid4())]}
    assert quality._next(frozen, scope, base, [task, second, last]) is None
    task.state = "FAILED"
    with pytest.raises(ValueError, match="未通过"):
        quality._next(frozen, scope, base, [task])
    with pytest.raises(ValueError, match="冻结输入"):
        quality._next(replace(frozen, digest="changed"), scope, base, [task])
    with pytest.raises(ValueError, match="版本不匹配"):
        quality._next(frozen, {**scope, "prompt_ids": batch()["prompt_ids"]}, base, [])


@pytest.mark.parametrize("has_base", [True, False])
def test_plan_and_send_reject_change(monkeypatch: pytest.MonkeyPatch, has_base: bool) -> None:
    frozen, scope, base = _sample()
    if not has_base:
        scope["base_version_id"] = None
    sid = validate_batch(scope)
    head = SimpleNamespace(id=base) if has_base else None
    current = AsyncMock(return_value=(None, head))
    check = AsyncMock()
    monkeypatch.setattr(quality, "check_quality_batch", check)
    monkeypatch.setattr(quality, "current", current)
    monkeypatch.setattr(quality, "freeze_report", AsyncMock(return_value=frozen))
    handler = MagicMock()
    handler.session.return_value = sid
    handler.allowed = AsyncMock(return_value=frozen.coverage.content_id)
    db = AsyncMock()
    db.scalar.return_value = None
    db.scalars.return_value = []
    handler.stack.runtime.database.session.return_value.__aenter__.return_value = db
    plan = asyncio.run(quality.plan_quality_summary(handler, scope))
    assert plan
    assert plan.draft.kind == "live.summary"
    assert check.await_count == 2
    stage, run, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    monkeypatch.setattr(
        stage.handler.stack.runtime.database, "session", handler.stack.runtime.database.session
    )

    async def check_send() -> None:
        await stage.authority()

    asyncio.run(check_send())
    current.return_value = (None, SimpleNamespace(id=uuid4()))
    with pytest.raises(TaskSuperseded):
        asyncio.run(check_send())
    with pytest.raises(ValueError, match="基线"):
        asyncio.run(stage._check_chapter_base(db, lock=True))
    assert current.await_args
    assert current.await_args.kwargs["lock"]
    run.assert_not_awaited()
