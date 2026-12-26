"""按实际请求编译总结与阶段报告，确保裁剪阶段后仍保留写作约束。"""

from datetime import UTC, datetime

import pytest

from finintel.ai.models import PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompts import PromptCompiler
from finintel.ai.summary_stages import summary_profile
from test_ai_prompts import resources, snapshot


@pytest.mark.parametrize(
    ("code", "edition", "profile"),
    [
        ("PT-010", None, "chapter_page"),
        ("PT-010", None, "chapter_merge"),
        ("PT-010", "概览", "overview"),
        ("PT-010", "详述", "detail"),
        ("PT-010", "综述", "overview"),
        ("PT-010", "补充", "overview"),
        ("PT-027", None, None),
    ],
)
def test_summary_attribution_survives_compilation(
    code: str, edition: str | None, profile: str | None
) -> None:
    quote = "有观众说应该减仓。如果没有消息，我不会这样建议。"
    payload: dict[str, object] = {
        "content_meta": {"anchor_coverage": "all-v1"} if profile == "chapter_page" else {},
        "timeline": [{"heading": "问答", "anchor_refs": ["s1"]}],
        "coverage": {},
        "intelligence": [],
    }
    if edition is not None:
        payload["edition"] = edition
    if code == "PT-010":
        assert summary_profile(payload, None) == profile
    envelope = PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 12, 26, tzinfo=UTC),
        knowledge_cutoff=None,
        anchors=(PromptAnchor(ref="s1", text=quote, location={}),),
        payload=payload,
    )
    system, data = PromptCompiler(resources()).compile(snapshot(code), envelope).messages
    assert system.trust == "trusted"
    assert "评论区" in system.content
    assert "不把转述写成博主的建议" in system.content
    assert "保留原句的否定和假设" in system.content
    assert "同一对象中的键只写一次" in system.content
    if code == "PT-010":
        assert "不补写条件或答案" in system.content
        assert "顶层只有 decision 和 output 两个键" in system.content
        assert "不能改成“仓位”" in system.content
        assert ("不重建问句或假设" in system.content) == (edition is None)
        assert ("另起一句写评论区" in system.content) == (edition == "详述")
    assert quote not in system.content
    assert quote in data.content
