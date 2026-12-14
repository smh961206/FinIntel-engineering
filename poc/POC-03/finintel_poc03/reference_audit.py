from __future__ import annotations

import json
from pathlib import Path

import yaml


def run(references_path: Path, output: Path) -> dict[str, object]:
    data = yaml.safe_load(references_path.read_text(encoding="utf-8"))
    by_key = {item["key"]: item for item in data["repositories"]}
    supplemental = data.get("supplemental_repositories", [])
    supplemental_by_key = {item["key"]: item for item in supplemental}
    assert by_key["douyin_monitor"]["reuse_gate"] == "blocked"
    assert by_key["bili_video"]["reuse_gate"] == "logic_reference_only"
    assert by_key["douyin_live_recorder"]["reuse_gate"] == "reference_only"
    assert supplemental_by_key["smh_douyin_live_recorder"]["license"] == "MIT"
    assert supplemental_by_key["smh_douyin_live_recorder"]["reuse_gate"] == "audited_adapted_code"
    assert supplemental_by_key["smh_douyin_live_recorder"]["notice"] == ("THIRD_PARTY_NOTICES.md")
    result = {
        "source_report": data["source_report"],
        "repositories": data["repositories"],
        "supplemental_repositories": supplemental,
        "source_copied": False,
        "dependency_reuse": False,
        "result": "PASS_WITH_AUDITED_ADAPTATION",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result
