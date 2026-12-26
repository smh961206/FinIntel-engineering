from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from finintel.ai.models import PromptEnvelope, RunMode
from finintel.ai.prompt_governance import (
    DECISION_PROTOCOL,
    REPAIR_PROTOCOL,
    candidate_owns_business_rules,
    template_owns_business_rules,
    without_legacy_requirements,
)
from finintel.ai.prompts import PromptCompiler, _template_variables
from finintel.ai.runtime import _initial_messages, _repair_messages
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.transcript_final import analysis_envelope, page_payload, summary_payload
from test_ai_prompts import envelope, resources, snapshot


@pytest.mark.parametrize("code", ["PT-003", "PT-004", "PT-010", "PT-027"])
def test_source_rules_are_frozen_in_prompt_version(code: str) -> None:
    base = snapshot(code)
    assert f"v{base.template.version}" in base.task.body.splitlines()[0]
    variables = _template_variables(resources(), base.template)
    assert template_owns_business_rules(variables)
    assert candidate_owns_business_rules(code, base.task.body, {})
    payload = without_legacy_requirements(
        {"requirements": "旧宿主业务要求", "kept": "input"}, variables
    )
    assert payload == {"kept": "input"}


def test_legacy_payload_remains_replayable() -> None:
    payload = {"requirements": "旧版本输入", "kept": "input"}
    assert without_legacy_requirements(payload, {}) == payload
    assert not template_owns_business_rules({})


@pytest.mark.parametrize("code", ["PT-004", "PT-010"])
def test_effective_new_request_has_no_code_owned_business_requirements(code: str) -> None:
    legacy = snapshot(code)
    owned = snapshot(code)
    owned.task.variables = _template_variables(resources(), owned.template)
    line = Line(
        anchor_id=uuid4(),
        raw_version_id=uuid4(),
        corrected_version_id=None,
        start_ms=0,
        end_ms=1000,
        precision="PTS",
        raw_text="原文",
        text="原文",
    )
    now = datetime(2026, 12, 23, tzinfo=UTC)
    coverage = Coverage(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        duration_ms=1000,
        audio_ms=1000,
        transcribed_ms=1000,
        corrected_ms=0,
        audio_bps=16000,
        transcribed_bps=16000,
        corrected_bps=0,
        partial=False,
        gaps=(),
        lines=(line,),
    )
    payload = (
        page_payload((line,))
        if code == "PT-004"
        else summary_payload(coverage, ({"entries": [], "coverage_notes": []},), (line,))
    )
    assert "requirements" in payload
    assert "requirements" not in analysis_envelope(owned, coverage, (line,), payload).payload
    assert "requirements" in analysis_envelope(legacy, coverage, (line,), payload).payload


def test_small_edit_does_not_claim_prompt_ownership() -> None:
    body = snapshot("PT-010").task.body
    assert not candidate_owns_business_rules("PT-010", "小改后的旧模板", {})
    assert candidate_owns_business_rules("PT-010", body, {})


def test_host_protocol_is_explicit_and_separate_from_business_rules() -> None:
    compiled = PromptCompiler(resources()).compile(snapshot("PT-020"), envelope())
    messages = _initial_messages(compiled)
    assert [item.content for item in messages[:2]] == [
        compiled.messages[0].content,
        DECISION_PROTOCOL,
    ]
    repair = _repair_messages(messages, "{}", "校验失败")[-1]
    assert repair.content == f"{REPAIR_PROTOCOL}\n校验错误：校验失败"


@pytest.mark.parametrize(
    ("code", "phase"),
    [
        ("PT-003", None),
        ("PT-004", None),
        ("PT-027", None),
        *(("PT-010", phase) for phase in (None, "概览", "综述", "补充", "详述")),
    ],
)
def test_live_editorial_rules_survive_stage_compilation(code: str, phase: str | None) -> None:
    """每个实际发送阶段都带有读者文案规则，旧摘要和原话仅作输入。"""
    frozen = snapshot(code)
    payload: dict[str, object] = dict.fromkeys(frozen.template.required_payload_keys)
    if phase:
        payload["edition"] = phase
    old = "本窗主播未给出数据、来源或口径。"
    payload["current_entries" if code == "PT-003" else "timeline"] = [{"summary": old}]
    sample = PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 12, 26, tzinfo=UTC),
        knowledge_cutoff=None,
        payload=payload,
    )
    compiled = PromptCompiler(resources()).compile(frozen, sample)
    system, data = compiled.messages
    assert "统一称“博主”" in system.content
    assert "主播" not in system.content
    assert "不得描述处理窗口" in system.content
    assert "不列举未提及" in system.content
    assert "保留判断的前提" in system.content
    assert "政策窗口" in system.content
    assert "披露缺失" in system.content
    assert old in data.content
    if code == "PT-003":
        assert "current_entries 仅供衔接和去重" in system.content
        assert "只有重复或寒暄时" in system.content
    if code == "PT-027":
        assert "统一写在 limitations" in system.content
