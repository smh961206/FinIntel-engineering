from __future__ import annotations

import json
from pathlib import Path

from finintel_poc03.reconcile_recording import reconcile


def test_reconcile_uses_session_delta_without_overwriting_raw_evidence(tmp_path: Path) -> None:
    raw = tmp_path / "raw.json"
    output = tmp_path / "reconciled.json"
    raw.write_text(
        json.dumps(
            {
                "status": "FAIL",
                "request_budget": {"usage": {"media_bytes": 900}},
                "single_upstream": {"bytes_transmitted": 400},
                "checks": {
                    "single_local_ffmpeg_upstream": True,
                    "media_bytes_match_relay": False,
                },
            }
        ),
        encoding="utf-8",
    )
    before = raw.read_bytes()
    result = reconcile(raw, output, baseline_media_bytes=500)
    assert result["status"] == "PASS"
    assert result["session_media_bytes"] == 400
    assert result["checks"]["media_bytes_match_relay"] is True
    assert result["post_run_reconciliation"]["media_transferred_again"] is False
    assert raw.read_bytes() == before
