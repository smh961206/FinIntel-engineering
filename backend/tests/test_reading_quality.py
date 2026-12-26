"""合成 PromptReviewResult 和标注，只验证离线对照工具。"""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from reading_quality import compare_reports, labels, main


def sample(key: str, case_id: str = "E39") -> tuple[dict[str, Any], dict[str, Any]]:
    reference = labels()[case_id]
    versions = [str(uuid4()) for _ in reference["context"]["segments"]]
    reference.update(id=key, sample_version_ids=versions)

    def side() -> dict[str, Any]:
        return {
            "valid": True,
            "output": deepcopy(reference["output"]),
            "reason": None,
            "elapsed_ms": 20,
            "model": "deepseek-flash",
            "agent_run_id": str(uuid4()),
            "input_tokens": 80,
            "output_tokens": 12,
            "cost_cny": "0.00010000",
            "cost_unknown": False,
        }

    return reference, {
        "mode": "provider",
        "task_code": "PT-026",
        "sample_version_ids": versions.copy(),
        "safe_to_review": True,
        "baseline": side(),
        "candidate": side(),
    }


def test_scores_use_identical_pairs_and_exclude_invalid_and_missing_windows() -> None:
    first, good = sample("a")
    good["baseline"]["output"]["sentence_end_refs"].insert(0, "s0:10")
    second, bad = sample("b", "E41")
    bad["candidate"]["output"]["paragraph_end_refs"].remove("s0:5")
    forced, mandatory = sample("c", "E43")
    missing, _ = sample("d")
    result = compare_reports(
        {"a": first, "b": second, "c": forced, "d": missing},
        {"a": good, "b": bad, "c": mandatory, "e": None},
    )
    assert result["总窗口"] == 5
    assert result["可评窗口"] == 1
    assert result["不可评窗口"] == 4
    assert result["不可评原因"] == {
        "b": "标注、窗口或断点无效",
        "c": "只有必选断点",
        "d": "缺少评测报告",
        "e": "缺少标注",
    }
    assert result["基线"]["总窗口"] == result["候选"]["总窗口"] == 1
    assert result["基线"]["句末"] == {"命中": 2, "漏切": 0, "误切": 1, "F1": 0.8}
    assert result["候选"]["句末"]["F1"] == 1
    assert result["运行关联"]["a"]["基线运行"] == good["baseline"]["agent_run_id"]
    assert result["运行关联"]["a"]["候选运行"] == good["candidate"]["agent_run_id"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mode", "replay"),
        ("task_code", "PT-025"),
        ("safe_to_review", False),
        ("safe_to_review", "true"),
        ("candidate.valid", False),
        ("candidate.reason", "不要打印原文"),
        ("candidate.output", None),
        ("baseline.cost_unknown", True),
        ("candidate.cost_cny", None),
        ("candidate.cost_cny", "NaN"),
        ("candidate.cost_cny", "Infinity"),
        ("candidate.cost_cny", "-1"),
        ("candidate.agent_run_id", None),
        ("candidate.model", "deepseek-v4-pro"),
        ("baseline.simulated", True),
    ],
)
def test_rejects_unusable_report_without_disclosing_text(field: str, value: object) -> None:
    reference, report = sample("a")
    key, _, name = field.partition(".")
    if name:
        report[key][name] = value
    else:
        report[key] = value
    result = compare_reports({"a": reference}, {"a": report})
    assert result["可评窗口"] == 0
    assert result["状态"] == "无可评分窗口"
    assert result["不可评原因"]["a"]
    assert result["基线"] is None
    assert result["候选"] is None
    text = json.dumps(result, ensure_ascii=False)
    assert "不要打印原文" not in text
    assert reference["context"]["segments"][0] not in text


def test_rejects_duplicate_sample_or_run_without_discarding_adjacent_windows() -> None:
    first, left = sample("a")
    second, right = sample("b")
    second["sample_version_ids"][0] = right["sample_version_ids"][0] = left["sample_version_ids"][
        -1
    ]
    references = {"a": first, "b": second}
    reports = {"a": left, "b": right}
    assert compare_reports(references, reports)["可评窗口"] == 2
    right["candidate"]["agent_run_id"] = left["baseline"]["agent_run_id"]
    assert compare_reports(references, reports)["不可评窗口"] == 2
    right["candidate"]["agent_run_id"] = str(uuid4())
    second["sample_version_ids"] = right["sample_version_ids"] = left["sample_version_ids"]
    assert compare_reports(references, reports)["不可评窗口"] == 2


def test_requires_exact_ordered_versions_and_two_distinct_known_model_runs() -> None:
    reference, report = sample("a")
    reports = {"a": report}
    references = {"a": reference}
    report["sample_version_ids"].reverse()
    assert compare_reports(references, reports)["可评窗口"] == 0
    report["sample_version_ids"].reverse()
    report["candidate"]["agent_run_id"] = report["baseline"]["agent_run_id"]
    assert compare_reports(references, reports)["可评窗口"] == 0
    report["candidate"]["agent_run_id"] = str(uuid4())
    report["baseline"]["model"] = report["candidate"]["model"] = "fake"
    assert compare_reports(references, reports)["可评窗口"] == 0
    report["baseline"]["model"] = report["candidate"]["model"] = "deepseek-v4-pro"
    assert compare_reports(references, reports)["可评窗口"] == 1
    del report["baseline"]["cost_unknown"]
    assert compare_reports(references, reports)["可评窗口"] == 0
    del reference["sample_version_ids"]
    assert compare_reports(references, reports)["不可评原因"]["a"] == "标注输入版本不完整"


def test_cli_both_modes_and_rejection_of_ambiguous_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reference, report = sample("a")
    cases, reports, raw = (tmp_path / name for name in ("cases.jsonl", "reports.json", "raw.json"))
    cases.write_text(json.dumps(reference))
    reports.write_text(json.dumps({"a": report}))
    raw.write_text(json.dumps({"a": report["baseline"]["output"]}))
    main(["--cases", str(cases), "--reports", str(reports)])
    assert json.loads(capsys.readouterr().out)["可评窗口"] == 1
    main([str(raw), str(raw), "--cases", str(cases)])
    assert json.loads(capsys.readouterr().out)["基线"]["总窗口"] == 1
    with pytest.raises(SystemExit):
        main([str(raw), str(raw), "--reports", str(reports), "--cases", str(cases)])
    reports.write_text('{"不要打印原文":{},"不要打印原文":{}}')
    with pytest.raises(SystemExit):
        main(["--reports", str(reports), "--cases", str(cases)])
    assert "不要打印原文" not in capsys.readouterr().err
    cases.write_text((json.dumps(reference) + "\n") * 2)
    reports.write_text(json.dumps({"a": report}))
    with pytest.raises(SystemExit):
        main(["--reports", str(reports), "--cases", str(cases)])
