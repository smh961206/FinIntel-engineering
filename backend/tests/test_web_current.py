"""将前端生成的清单与服务端契约对照。只读当前说明，不重写历史验收。"""

from pathlib import Path

from finintel.ai.prompt_review import ReviewSpec
from finintel.ai.resources import AIResources
from finintel.ai.scene_routing import SummaryProfiles
from finintel.ai.summary_stages import STAGES
from finintel.live_policy import LIVE_REVIEW_KINDS
from finintel.summary_phases import (
    EDITIONS,
    LEGACY_EDITIONS,
    PROFILE_PHASES,
    REPLAY_PHASES,
)
from finintel.task_stages import STAGE_LABELS

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = (ROOT / "docs/design/web-current.md").read_text()


def rows(section: str) -> list[list[str]]:
    body = REFERENCE.split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
    return [
        [value.strip() for value in line.strip("|").split("|")]
        for line in body.splitlines()
        if line.startswith("|")
    ][2:]


def test_business_templates_and_review_permissions() -> None:
    manifest = AIResources(ROOT).manifest
    statuses = {t.code: t.integration for t in manifest.templates}
    catalog = rows("提示词工程")
    assert {code for code, _, _ in catalog} >= {k for k, v in statuses.items() if v == "pilot"}
    for code, kind, _ in catalog:
        assert statuses[code] == ("offline" if kind == "—" else "pilot"), code
    assert {code: kind for code, kind, _ in catalog if kind != "—"} == LIVE_REVIEW_KINDS
    live = [(kind, label) for group, kind, label in rows("任务中心筛选项") if group == "直播处理"]
    assert live == list(STAGE_LABELS.items())


def test_summary_profiles_and_historical_inputs() -> None:
    profiles = rows("PT-010 下播整场总结")
    assert list(SummaryProfiles.model_fields) == list(PROFILE_PHASES)
    assert [(key, label) for key, label, _, _ in profiles] == list(PROFILE_PHASES.items())
    assert [label for _, label, mode, _ in profiles if mode == "可切换"] == [
        name for name in EDITIONS if name not in LEGACY_EDITIONS
    ]
    for name in LEGACY_EDITIONS:
        assert f"{name}（旧版）" in REFERENCE
    assert "全文、分章、" + "、".join(STAGES[:3]) in REFERENCE
    assert set(
        ReviewSpec.model_json_schema()["properties"]["summary_phase"]["anyOf"][0]["enum"]
    ) == set(REPLAY_PHASES)
