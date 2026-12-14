from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from finintel_poc03 import reference_audit


def test_supplemental_douyin_reference_is_audited(tmp_path: Path) -> None:
    output = tmp_path / "reference-audit.json"

    result = reference_audit.run(Path("fixtures/references.yaml"), output)

    entries = cast(list[dict[str, Any]], result["supplemental_repositories"])
    supplemental = {item["key"]: item for item in entries}
    reference = supplemental["smh_douyin_live_recorder"]
    assert reference["commit"] == "f731dd283fa3035695d809e9829a56c90ac959af"
    assert reference["license"] == "MIT"
    assert reference["reuse_gate"] == "audited_adapted_code"
    assert reference["notice"] == "THIRD_PARTY_NOTICES.md"
    assert "blind_source_copy" in reference["blocked_patterns"]
    assert "disabled_tls_verification" in reference["blocked_patterns"]
    assert reference["bilibili_reference_files"] == [
        "src/spider.py",
        "src/stream.py",
        "src/bilibili_network.py",
    ]
    output_data = json.loads(output.read_text(encoding="utf-8"))
    assert output_data["source_copied"] is False
    assert output_data["result"] == "PASS_WITH_AUDITED_ADAPTATION"
