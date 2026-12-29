"""M1-07 对照短场、长场、全页本地摘录和历史冻结。所有正文均为合成。"""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from finintel.ai.models import AgentOutcomeKind, ProviderUsage
from finintel.ai.prompt_governance import PROMPT_OWNED_RULES
from finintel.ai.prompts import PromptCompiler
from finintel.ai.runtime import AgentRuntime
from finintel.summary_focus import POLICY
from finintel.timeline.analysis import Plan
from finintel.timeline.edition import compact_envelope, restore
from finintel.timeline.summary_tasks import (
    chapter_excerpt,
    fits,
    navigation,
    overview_node,
    pack_pages,
)
from finintel.timeline.transcript_final import analysis_envelope
from test_ai_prompts import resources
from test_ai_strict_validation import validator
from test_analysis_round_policy import draft, pilot
from test_pt010_density_replay import report, sample, section
from test_summary_stage_recovery import _execution, _fixture, _task


def _plan(count: int) -> Plan:
    frozen = _fixture(count)
    frozen.summary.task.variables = {"business_rules_source": PROMPT_OWNED_RULES}
    material = {
        11: "央行对货币政策作出说明。",
        12: "稳市政策值得关注。",
        13: "我预计增量政策仍需观察。",
        count // 2 - 1: "截至上月末，",
        count // 2: "宽基ETF净流入12亿元。",
        count // 2 + 1: "相比上月净流出有所改善。",
        count // 2 + 2: "中长期资金也在流入。",
        count - 10: "这与投资者的感受",
        count - 9: "存在明显反差。",
        count - 8: "我更正一下，不能认为风险消失。",
    }
    lines = tuple(
        line.model_copy(update={"text": material.get(i, "谢谢大家支持新书。")})
        for i, line in enumerate(frozen.coverage.lines)
    )
    coverage = frozen.coverage.model_copy(update={"lines": lines})
    frozen = replace(frozen, coverage=coverage)
    leaves = tuple(chapter_excerpt(page) for page in pack_pages(coverage, 8192))
    return Plan(
        replace(draft("PT-010"), handler="live.analysis"),
        frozen.summary,
        coverage.content_id,
        frozen=frozen,
        chapters=leaves,
        leaf_chapters=leaves,
    )


@pytest.mark.parametrize("count", [80, 626, 970, 1448, 5010])
def test_whole_session_recovers_topics_from_local_pages(
    count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(count)
    assert plan.frozen
    coverage = plan.frozen.coverage
    stage, run, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    (node,) = stage.editions("overview")
    assert fits(node)
    assert node == stage.editions("overview")[0]
    assert node.lines == tuple(sorted(set(node.lines), key=lambda line: line.start_ms))
    assert len(node.lines) <= min(count, len(plan.chapters) + 180)
    assert set(
        coverage.lines[11:14]
        + coverage.lines[count // 2 - 1 : count // 2 + 3]
        + coverage.lines[-10:-7]
    ) <= set(node.lines)
    assert node.payload["content_meta"]["focus_groups"] == 2
    assert len(node.payload["chapters"]) == len(plan.chapters)
    envelope = analysis_envelope(plan.snapshot, coverage, node.lines, node.payload)
    compact = compact_envelope(envelope)
    assert compact == compact_envelope(envelope, replay=True)
    compiled = PromptCompiler(resources()).compile(plan.snapshot, compact)
    assert POLICY in compiled.messages[0].content
    assert "原始稿" not in compiled.messages[1].content
    assert "净流入12亿元" in compiled.messages[1].content
    assert sum(len(m.content.encode()) for m in compiled.messages) < 46000 * 4

    # 经正文引用进入详述时，仍回查整页，没有用抽样片段替代。
    ref = str(coverage.lines[count // 2].anchor_id)
    stage.plan = replace(plan, overview={"sections": [section("专题｜资金", "资金动向", ref)]})
    detail = stage.editions("detail")
    assert any(coverage.lines[count // 2] in part.lines for part in detail)
    assert all("focus_policy" not in part.payload["content_meta"] for part in detail)
    run.assert_not_called()

    plan.snapshot.task.body = "专题版 v1.3.7"
    (legacy,) = stage.editions("overview")
    assert legacy.lines == navigation(coverage, plan.chapters, full=count == 80).lines
    assert "focus_policy" not in legacy.payload["content_meta"]
    assert set(legacy.lines) <= set(node.lines)


def test_daily_and_weak_signals_do_not_impose_financial_subjects() -> None:
    coverage = sample("新书到货了。", "我说的是黄金周。", "听得到吗？", "听得到吗？")
    node = navigation(coverage, (chapter_excerpt(coverage.lines),), full=True)
    assert overview_node(node, focused=True) == node


@pytest.mark.parametrize("bad", ["brief", "sections", "both"])
@pytest.mark.parametrize("repaired", [True, False])
def test_one_repair_only_for_missing_financial_references(
    bad: str, repaired: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(970)
    assert plan.frozen
    stage, _, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    (node,) = stage.editions("overview")
    plan = replace(plan, node=node)
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(stage.coverage.session_id)))
    request = request.model_copy(update={"extra_metadata": {"request_profile": "overview"}})
    refs = {line.text: f"s{i}" for i, line in enumerate(node.lines, 1)}
    policy = refs["我预计增量政策仍需观察。"]
    flow = refs["宽基ETF净流入12亿元。"]
    good = report(
        "博主认为增量政策尚待观察，宽基ETF有资金流入。",
        section("结论｜政策预期", "博主对增量政策持观察态度。", policy),
        section("专题｜资金流向", "博主提到宽基ETF净流入12亿元。", flow),
        title="增量政策与资金变化",
    )
    weak = report(
        "直播围绕新书展开。",
        section("结论｜致谢", "博主感谢读者。", "s1"),
        section("专题｜互动", "读者支持新书。", "s1"),
        title="书籍互动",
    )
    invalid = {**good}
    if bad != "sections":
        invalid.update(brief=weak["brief"], brief_anchor_refs=["s1"])
    if bad != "brief":
        invalid["sections"] = weak["sections"]

    def reply(output: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(
            reservation_id=uuid4(),
            cost_unknown=False,
            simulated_cost=False,
            response=SimpleNamespace(
                usage=ProviderUsage(),
                finish_reason="stop",
                content=json.dumps({"decision": "final", "output": output}, ensure_ascii=False),
            ),
        )

    agent = MagicMock(spec=AgentRuntime)
    agent.compiler = PromptCompiler(resources())
    agent.validator = validator()
    agent.providers = MagicMock()
    agent.providers.registration_for_role.return_value.provider_name = "deepseek"
    agent._create_run.return_value = uuid4()
    agent._chat_with_budget.side_effect = [reply(invalid), reply(good if repaired else invalid)]
    claim = MagicMock(input_manifest=_task(plan, "RUNNING").input_manifest)
    result = asyncio.run(AgentRuntime.run(agent, request, claim, frozen_snapshot=plan.snapshot))
    assert result.trace.repair_attempts == 1
    assert agent._chat_with_budget.await_count == 2
    assert "summary_focus" in agent._chat_with_budget.await_args.kwargs["messages"][-1].content
    if repaired:
        assert result.kind == AgentOutcomeKind.VALIDATED
        assert result.output == good
        stage.validate(node, restore(result.output, request.envelope))
    else:
        assert result.kind == AgentOutcomeKind.FAILURE
        assert result.output is None
