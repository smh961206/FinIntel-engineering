"""PT-010 编辑规则须随本次冻结正文编译，不能污染已发布旧稿。"""

import json
from datetime import UTC, datetime

import pytest

from finintel.ai.models import PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompts import PromptCompiler, _template_variables
from finintel.ai.summary_stages import summary_profile
from test_ai_prompts import resources, snapshot


@pytest.mark.parametrize(
    ("edition", "profile"),
    [
        (None, "chapter_page"),
        (None, "chapter_merge"),
        ("概览", "overview"),
        ("详述", "detail"),
        ("综述", "overview"),
        ("补充", "overview"),
    ],
)
def test_density_rules_in_frozen_request(edition: str | None, profile: str) -> None:
    source = resources()
    frozen = snapshot("PT-010")
    frozen.task.variables = _template_variables(source, frozen.template)
    adopted = "甲厂预计销量增长 15%，若审批延迟则无法按期交付。"
    payload: dict[str, object] = {
        "content_meta": {"anchor_coverage": "all-v1"} if profile == "chapter_page" else {},
        "timeline": [{"heading": "产能讨论", "anchor_refs": ["s1"]}],
        "final_transcript": [{"ref": "s1", "text": adopted}],
        "coverage": {},
        "intelligence": [],
    }
    if edition:
        payload["edition"] = edition
    assert summary_profile(payload, None) == profile
    request = PromptEnvelope(
        task_code="PT-010",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 12, 27, tzinfo=UTC),
        knowledge_cutoff=None,
        anchors=(PromptAnchor(ref="s1", text="原稿误听 5%", location={}),),
        payload=payload,
    )
    compiled = PromptCompiler(source).compile(frozen, request)
    assert compiled.compiler_version == "summary-compiler-v2"
    assert compiled.prompt_version_ids[-1] == frozen.task.id
    system, data = compiled.messages
    assert "按信息密度决定篇幅" in system.content
    assert "不写“无财经内容”" in system.content
    assert "跨页去重" in system.content
    assert "关键数字连同主体" in system.content
    assert "只作定性概括" not in system.content
    assert ("引用覆盖与阅读篇幅分开" in system.content) == (edition is None)
    assert ("单一日常事项只写一个小节" in system.content) == (edition == "详述")
    assert ("不虚构结论" in system.content) == (edition in ("概览", "综述"))
    assert adopted not in system.content
    sent = json.loads(data.content.split("\n", 1)[1])
    assert sent["anchors"][0]["text"] == adopted
    assert "final_transcript" not in sent["payload"]
    assert request.anchors[0].text == "原稿误听 5%"
    assert request.payload == payload


def test_frozen_legacy_body_does_not_inherit_candidate_rules() -> None:
    old = snapshot("PT-010")
    old.task.body = (
        "# PT-010 直播完整总结 · 专题版 v1.3.6\n只作定性概括\n"
        "【综述】\n旧综述\n【补充】\n旧补充\n【详述】\n旧详述\n"
        "【分章】\n旧分章\n【输出】\n旧输出"
    )
    request = PromptEnvelope(
        task_code="PT-010",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 12, 27, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={**dict.fromkeys(old.template.required_payload_keys), "edition": "概览"},
    )
    compiled = PromptCompiler(resources()).compile(old, request)
    text = compiled.messages[0].content
    assert "只作定性概括" in text
    assert "旧综述" in text
    assert "旧补充" in text
    assert "按信息密度决定篇幅" not in text
    assert (
        compiled.prompt_hashes
        != PromptCompiler(resources()).compile(snapshot("PT-010"), request).prompt_hashes
    )
