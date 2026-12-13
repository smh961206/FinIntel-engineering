from __future__ import annotations

import json
from pathlib import Path

import yaml


def run(references_path: Path, output: Path) -> dict[str, object]:
    data = yaml.safe_load(references_path.read_text(encoding="utf-8"))
    by_key = {item["key"]: item for item in data["repositories"]}
    assert by_key["douyin_monitor"]["reuse_gate"] == "blocked"
    assert by_key["bili_video"]["reuse_gate"] == "logic_reference_only"
    assert by_key["douyin_live_recorder"]["reuse_gate"] == "reference_only"
    result = {
        "source_report": data["source_report"],
        "repositories": data["repositories"],
        "source_copied": False,
        "dependency_reuse": False,
        "result": "PASS_WITH_COPY_BLOCKED",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result
