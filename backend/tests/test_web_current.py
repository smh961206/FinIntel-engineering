"""将前端生成的清单与服务端契约对照。只读当前说明，不重写历史验收。"""

from pathlib import Path
from typing import get_args

import yaml

from finintel.ai.prompt_review import ReviewSpec
from finintel.ai.resources import AIResources
from finintel.ai.scene_routing import SceneRoute, SummaryProfiles
from finintel.ai.summary_stages import STAGES
from finintel.config.models import CorrectionPilot
from finintel.live_policy import LIVE_REVIEW_KINDS
from finintel.runtime.models import CorrectionSource
from finintel.summary_phases import (
    EDITIONS,
    LEGACY_EDITIONS,
    PROFILE_PHASES,
    REPLAY_PHASES,
)
from finintel.task_stages import STAGE_LABELS
from finintel.timeline.progress import LiveAnalysisProgress
from finintel.transcription.reading_layout import ReadingSource
from finintel.transcription.reading_layout_jobs import PROMPT as READING
from finintel.transcription.real_correction import PROMPT as CORRECTION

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


def test_transcript_optimization_decisions_and_current_plan() -> None:
    plan = yaml.safe_load((ROOT / "docs/development/backlog.yaml").read_text())
    tasks = {task["id"]: task for task in plan["tasks"]}
    correction = tasks["M1-03"]["transcript_policy"]
    reading = tasks["M1-04"]["reading_policy"]
    assert correction["decision"] == reading["decision"] == "ADR-304"
    assert correction["correction"] == CORRECTION == "PT-025"
    assert reading["semantic"] == READING == "PT-026"
    assert correction["asr_short_merge"] == "planned"
    assert correction["correction_risk_filter"] == "cancelled"
    assert reading["rule_based_segmentation"] == "deferred"
    for key in ("M1-08", "M2-03", "M3-01"):
        assert correction["decision"] in tasks[key]["transcript_304"]
    for model in (CorrectionPilot, SceneRoute):
        assert {"auto_apply", "risk_filter", "correction_risk_filter"}.isdisjoint(
            model.model_fields
        )
    prd = (ROOT / "docs/product/PRD.md").read_text().split("### FR-04 ", 1)[1].split("### ", 1)[0]
    assert all(
        term in prd
        for term in ("取消纠错风险筛选", "暂缓", "短碎片合并保留规划", READING, CORRECTION)
    )
    progress = yaml.safe_load((ROOT / "docs/development/progress.yaml").read_text())
    # 现行待办只引用决策。历史验证记录保留当时的实验范围。
    pending = progress["adr293_model_settings_20261225"]["pending"]
    assert correction["decision"] in pending
    assert not any(term in pending for term in ("风险筛选", "规则分段", "拼片"))


def test_transcript_source_contract_matches_server() -> None:
    from finintel.live_documents import Line

    contracts = yaml.safe_load((ROOT / "openapi.yaml").read_text())["components"]["schemas"]
    segment = contracts["TranscriptSegment"]
    assert set(segment["properties"]) == set(Line.model_fields)
    assert "audio_gap_after" not in segment["required"]
    assert {s["type"] for s in segment["properties"]["audio_gap_after"]["anyOf"]} == {
        "boolean",
        "null",
    }
    reading = contracts["TranscriptReadingBreaks"]["properties"]["source"]
    correction = contracts["TaskContext"]["properties"]["correction_source"]
    assert set(reading["enum"]) == set(get_args(ReadingSource))
    assert set(correction["enum"]) == {*get_args(CorrectionSource), None}
    progress = contracts["LiveAnalysisProgress"]
    assert set(progress["properties"]) == set(LiveAnalysisProgress.model_fields)
    example = LiveAnalysisProgress.model_validate(progress["example"])
    assert example.reading_bps == 9000
    assert example.correction_model_bps == 9700
