from typing import Any
from uuid import uuid4

import pytest

from finintel.ai.errors import PromptTemplateUnsafe, PromptVariableError
from finintel.ai.models import RunMode
from finintel.ai.prompt_review import validate_domain
from finintel.ai.prompts import PromptCompiler
from finintel.ai.scene_routing import model_scene
from finintel.ai.summary_history import SummarySnapshot, summarize
from finintel.ai.summary_stages import stage_body
from test_ai_prompts import envelope, resources, snapshot


@pytest.mark.parametrize("code", ["PT-003", "PT-010"])
def test_live_integration_does_not_shorten_deadline(code: str) -> None:
    scene = model_scene(resources().manifest.template(code))
    assert scene.integration == "pilot"
    assert scene.defaults.timeout_seconds == 90


@pytest.mark.parametrize("phase", ["综述", "补充", "详述", None])
def test_frozen_prompt_only_contains_current_stage(phase: str | None) -> None:
    frozen = snapshot("PT-010")
    data: dict[str, object] = dict.fromkeys(frozen.template.required_payload_keys)
    if phase:
        data["edition"] = phase
    sample = envelope(payload=data).model_copy(
        update={"task_code": "PT-010", "mode": RunMode.PIPELINE}
    )
    compiled = PromptCompiler(resources()).compile(frozen, sample)
    body = compiled.messages[0].content
    for name in ("综述", "补充", "详述"):
        assert (f"- {name}：" in body) == (phase == name)
    assert ("- 未提供 edition" in body) == (phase is None)
    assert "只输出符合 report" in body
    assert frozen.task.id in compiled.prompt_version_ids


def test_legacy_and_invalid_stages() -> None:
    body = snapshot("PT-010").task.body
    assert stage_body("原始模板", "详述") == "原始模板"
    with pytest.raises(PromptTemplateUnsafe):
        stage_body(body.replace("【详述】", "【补充】"), "详述")
    with pytest.raises(PromptVariableError):
        stage_body(body, "输出")


def test_replay_rejects_wrong_phase() -> None:
    sample = envelope(payload={"edition": "详述", "timeline": []})
    output = {
        "title": "阅读与创作",
        "brief": "谈及读书",
        "sections": [{"heading": "要点｜阅读", "text": "以阅读为例。"}],
    }
    with pytest.raises(ValueError, match="专题格式"):
        validate_domain("PT-010", sample, output)


def test_summary_review_rejects_evidence_or_non_creator_kind() -> None:
    sample = envelope(payload={"edition": "详述", "timeline": []})
    valid: dict[str, Any] = {
        "title": "阅读与创作",
        "brief": "谈及读书",
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "详述｜阅读｜缘由",
                "text": "主播说明了平时阅读的原因。",
                "kind": "creator_statement",
                "anchor_refs": ["s1"],
                "evidence_refs": [],
            }
        ],
        "limitations": [],
    }
    validate_domain("PT-010", sample, valid)
    for field, value in (
        ("kind", "verified_fact"),
        ("evidence_refs", ["e1"]),
        ("anchor_refs", []),
    ):
        invalid = {
            **valid,
            "sections": [{**valid["sections"][0], field: value}],
        }
        with pytest.raises(ValueError, match="逐字稿仅支持有原文依据的博主陈述"):
            validate_domain("PT-010", sample, invalid)
    invalid_brief = {**valid, "brief_evidence_refs": ["e1"]}
    with pytest.raises(ValueError, match="逐字稿仅支持有原文依据的博主陈述"):
        validate_domain("PT-010", sample, invalid_brief)


def test_history_fingerprint_and_metrics() -> None:
    def project(text: str) -> SummarySnapshot:
        return summarize(
            {
                "coverage": {"lines": [{"text": text}]},
                "view": {
                    "title": "阅读",
                    "brief": {"text": "概述"},
                    "sections": [
                        {"heading": "详述｜阅读｜缘由", "text": "故事", "anchor_ids": ["x", "x"]}
                    ],
                },
                "timeline": [{"summary": "故事"}],
            },
            revision=1,
            prompt_revision=2,
            version_id=uuid4(),
            model="fake",
            compact=False,
        )

    first = project("甲")
    assert first.sample_hash == project("甲").sample_hash
    assert first.sample_hash != project("乙").sample_hash
    assert first.sections[0].timeline_copy
    assert first.sections[0].references == 1
    assert first.sections[0].phase == "详述"


def test_v13_requires_complete_stage_markers_and_matching_final_transcript() -> None:
    frozen = snapshot("PT-010")
    with pytest.raises(PromptTemplateUnsafe):
        stage_body("专题版 v1.3.0\n只剩混合规则", "详述")
    data: dict[str, object] = dict.fromkeys(frozen.template.required_payload_keys)
    data.update(edition="详述", timeline=[], final_transcript=[{"text": "空引用"}])
    sample = envelope(payload=data).model_copy(
        update={"task_code": "PT-010", "mode": RunMode.PIPELINE, "anchors": ()}
    )
    with pytest.raises(PromptVariableError, match="数量"):
        PromptCompiler(resources()).compile(frozen, sample)
