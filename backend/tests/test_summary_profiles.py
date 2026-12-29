"""请求画像、冻结和 PT-010 阶段隔离，不访问外部服务。"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from finintel.ai.scene_routing import FrozenRoute, SceneRoute, default_route
from finintel.ai.service_policy import PolicyVersion, ServicePolicy, freeze_task_route
from finintel.ai.summary_stages import stage_body


def test_freeze_complete_profile_and_legacy_route() -> None:
    legacy = default_route("PT-010").model_copy(update={"profiles": None})
    assert legacy.resolve("detail") == legacy
    fields = legacy.model_dump()
    profiles = {
        name: {**fields, "max_tokens": 3001 + i, "timeout_seconds": 123 + i}
        for i, name in enumerate(("chapter_page", "chapter_merge", "overview", "detail"))
    }
    profiles["chapter_page"].update(
        model="flash", thinking=False, upgrade_chars=10, comparisons={"f" * 64: "pro"}
    )
    route = SceneRoute.model_validate({**fields, "profiles": profiles})
    db = AsyncMock()
    db.scalar.return_value = PolicyVersion(
        revision=7, published_at=None, policy=ServicePolicy(routes={"PT-010": route})
    ).model_dump(mode="json")
    manifest: dict[str, object] = {
        "runtime_handler": "live.analysis",
        "semantic_inputs": {"code": "PT-010"},
    }
    asyncio.run(freeze_task_route(db, manifest))
    db.scalar.return_value = None
    frozen = FrozenRoute.model_validate(manifest["chat_policy"])
    assert frozen.revision == 7
    for name, profile in profiles.items():
        assert frozen.route.resolve(name).model_dump() == profile
    assert frozen.route.resolve("chapter_page").choose(9) == "flash"
    assert frozen.route.resolve("chapter_page").choose(10) == "pro"
    with pytest.raises(ValidationError):
        ServicePolicy(routes={"PT-025": route})
    with pytest.raises(ValidationError):
        SceneRoute.model_validate({**fields, "profiles": {"detail": fields}})
    for retired in ({"auto_apply": False}, {"adaptive_pages": True}, {"split_detail": True}):
        with pytest.raises(ValidationError):
            SceneRoute.model_validate({**fields, **retired})


def test_summary_recommendations_and_retired_correction_setting() -> None:
    route = default_route("PT-010")
    assert route.profiles
    assert not route.profiles.chapter_page.thinking
    assert route.profiles.detail.max_tokens > route.profiles.overview.max_tokens
    assert route.profiles.overview.thinking
    assert "adaptive_pages" not in route.model_dump()
    assert "split_detail" not in route.model_dump()
    old = {**default_route("PT-025").model_dump(), "auto_apply": False}
    stored = PolicyVersion.model_validate(
        {"revision": 35, "published_at": None, "policy": {"routes": {"PT-025": old}}}
    )
    assert stored.policy.routes["PT-025"] == default_route("PT-025")
    assert "auto_apply" not in stored.model_dump_json()


def test_overview_compiles_both_sections_only() -> None:
    template = (Path(__file__).resolve().parents[2] / "prompts/tasks/pt-010.md").read_text()
    overview = stage_body(template, "概览")
    assert "结论｜短标题" in overview
    assert "回应｜观众问题" in overview
    assert "详述｜大主题" not in overview
    detail = stage_body(template, "详述")
    assert "回应｜观众问题" not in detail
    assert "结论｜短标题" not in detail
    assert "详述｜大主题｜小标题" in detail
    assert "逐节检查数值" in detail
    assert "逐节检查数值" in overview
    for body in (overview, detail, stage_body(template, None)):
        assert "title、brief 和所有 heading" in body
        assert "不能补成年份" in body
        assert "严禁写摘要者自己的编辑说明" in body
        assert "转给下一主体" in body
        assert "本节所引用的 anchors.text" in body
    assert "章节引用逐个列出" not in detail
    assert "章节引用逐个列出" in stage_body(template, None)


def test_summary_replay_uses_recorded_profile_before_generated_headings() -> None:
    from finintel.ai.scene_routing import SummaryProfiles
    from finintel.ai.summary_stages import summary_profile
    from finintel.summary_phases import PROFILE_PHASES

    assert PROFILE_PHASES.keys() == SummaryProfiles.model_fields.keys()
    payload = {"timeline": [{"heading": "最终逐字稿窗口"}]}
    assert summary_profile(payload, "chapter_merge") == "chapter_merge"
    assert summary_profile(payload, None) == "chapter_page"
    assert summary_profile({"content_meta": {"anchor_coverage": "all-v1"}}, None) == "chapter_page"
    assert summary_profile({"timeline": []}, None) == "chapter_merge"
    for phase in ("综述", "补充", "概览"):
        assert summary_profile({"edition": phase}, None) == "overview"
    assert summary_profile({"edition": "详述"}, None) == "detail"
    with pytest.raises(ValueError, match="未知总结画像"):
        summary_profile(payload, "unknown")
