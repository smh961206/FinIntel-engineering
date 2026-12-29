"""只模拟数据库，核对 PT-010 正式运行清单与历史评测输入。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai import runtime
from finintel.ai.prompt_governance import PROMPT_OWNED_RULES
from finintel.ai.prompts import PromptCompiler
from finintel.db.models import AgentRun
from finintel.timeline import review
from finintel.timeline.analysis import Plan
from finintel.timeline.summary_tasks import chapter_page, navigation, overview_node
from test_ai_prompts import resources
from test_analysis_round_policy import draft, pilot
from test_summary_stage_recovery import _chapter, _fixture


@pytest.mark.parametrize(
    ("profile", "phase", "corrections"),
    [
        ("chapter_page", None, False),
        ("chapter_merge", None, False),
        ("overview", "概览", False),
        ("detail", "详述", False),
        (None, "综述", True),
        (None, "综述", False),
    ],
)
def test_summary_review_round_trip(
    monkeypatch: pytest.MonkeyPatch, profile: str | None, phase: str | None, corrections: bool
) -> None:
    frozen = _fixture(3)
    if profile == "overview":
        lines = tuple(
            line.model_copy(update={"text": f"稳市和资金面变化的第{i}种可能"})
            for i, line in enumerate(frozen.coverage.lines)
        )
        frozen = replace(frozen, coverage=frozen.coverage.model_copy(update={"lines": lines}))
    coverage, snap = frozen.coverage, frozen.summary
    snap.task.variables = {"business_rules_source": PROMPT_OWNED_RULES}
    access = pilot(coverage.session_id)
    if profile == "chapter_page":
        node = chapter_page(coverage, coverage.lines)
    else:
        chapter = _chapter([str(x.anchor_id) for x in coverage.lines])
        # 故意与老版分页标题同名，归并必须仍按运行记录选择参数。
        chapter["title"] = "最终逐字稿窗口"
        node = navigation(coverage, (chapter,), full=bool(phase))
        if profile == "overview":
            node = overview_node(node, focused=True)
            assert node.payload["content_meta"]["focus_groups"] == 2
        if phase:
            node.payload.update(edition=phase, outline=[], chapters=[chapter["brief"]])
        if corrections:
            node.payload["corrections"] = {str(x.anchor_id): x.text for x in node.lines}
    plan = Plan(draft("PT-010"), snap, coverage.content_id, frozen=frozen, node=node)
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), access))
    claim = MagicMock(attempt_id=uuid4(), fence=1, content_id=coverage.content_id)
    claim.input_manifest = {
        "runtime_handler": "live.analysis",
        "semantic_inputs": {
            "code": "PT-010",
            "session_id": str(coverage.session_id),
            "edition": phase,
        },
    }
    service, uow = MagicMock(), MagicMock()
    monkeypatch.setattr(runtime, "UnitOfWork", uow)
    monkeypatch.setattr(runtime, "glossary_snapshot", AsyncMock(return_value=None))
    work = uow.return_value.__aenter__.return_value
    work.session.add = MagicMock()
    model = {"provider": "deepseek"}
    if profile:
        model["request_profile"] = profile
    asyncio.run(
        runtime.AgentRuntime._create_run(
            service,
            request=request,
            claim=claim,
            compiled=PromptCompiler(resources()).compile(snap, request.envelope),
            provider_snapshot=model,
        )
    )
    run = work.session.add.call_args_list[0].args[0]
    assert isinstance(run, AgentRun)
    service.prompts.historical_snapshot = AsyncMock(return_value=snap)
    session = MagicMock(content_id=coverage.content_id, state="CLOSED", ended_at=coverage.ended_at)
    service.database.session.return_value.__aenter__.return_value.get = AsyncMock(
        return_value=session
    )
    monkeypatch.setattr(review, "source_task", AsyncMock(return_value=(run, claim)))
    monkeypatch.setattr(review, "eligible", AsyncMock(return_value=coverage.content_id))
    monkeypatch.setattr(review, "ready_coverage", AsyncMock(return_value=coverage))
    spec = MagicMock(content_id=coverage.content_id)
    spec.request = MagicMock(task_code="PT-010", source_run_id=uuid4(), review_model="flash")
    replay = asyncio.run(review.analysis_request(service, spec, access))
    assert replay.envelope == request.envelope
    assert replay.input_version_ids == request.input_version_ids
    assert replay.extra_metadata["request_profile"] == (profile or "overview")

    original = run.input_manifest
    for invalid in (
        {"envelope_hash": "0" * 64},
        {"input_version_ids": [*original["input_version_ids"], str(uuid4())]},
    ):
        run.input_manifest = {**original, **invalid}
        with pytest.raises(ValueError, match="无法精确重建历史输入"):
            asyncio.run(review.analysis_request(service, spec, access))


def test_incompatible_candidate_stops_before_baseline_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path

    from finintel.ai import prompt_review
    from finintel.ai.errors import PromptVariableError
    from finintel.runtime.worker import WorkerExecutionError

    spec = MagicMock()
    spec.request.mode = "provider"
    spec.request.task_code = "PT-010"
    context = MagicMock(task_kind=prompt_review.REAL_KINDS["PT-010"])
    monkeypatch.setattr(prompt_review.ReviewSpec, "model_validate", MagicMock(return_value=spec))
    baseline, candidate = MagicMock(), MagicMock()
    monkeypatch.setattr(
        prompt_review, "frozen_snapshots", AsyncMock(return_value=(baseline, candidate))
    )
    service = MagicMock()
    service.database.session.return_value.__aenter__.return_value.scalar = AsyncMock(
        return_value=None
    )
    service.compiler.compile.side_effect = PromptVariableError("候选不兼容概览")
    handler = prompt_review.PromptReviewHandler(service, Path("unused"))
    request = MagicMock()
    monkeypatch.setattr(handler, "provider_request", AsyncMock(return_value=request))
    send = AsyncMock()
    monkeypatch.setattr(handler, "provider_side", send)
    with pytest.raises(WorkerExecutionError, match="候选不兼容概览") as error:
        asyncio.run(handler.execute(context))
    assert error.value.side_effect_state == "not_sent"
    service.compiler.compile.assert_called_once_with(candidate, request.envelope)
    send.assert_not_awaited()
