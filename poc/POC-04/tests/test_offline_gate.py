from __future__ import annotations

import asyncio
import json
from pathlib import Path

from finintel_poc04.offline_gate import generate

ROOT = Path(__file__).resolve().parents[1]


def test_stage_a_gate_writes_mock_only_evidence(tmp_path: Path) -> None:
    async def scenario() -> None:
        await generate(
            tmp_path / "evidence",
            ROOT / "fixtures" / "provider-contracts.json",
        )

        summary = json.loads((tmp_path / "evidence" / "summary.json").read_text())
        capabilities = json.loads(
            (tmp_path / "evidence" / "provider-capabilities.json").read_text()
        )

        assert summary["mode"] == "mock_only"
        assert summary["paid_provider_called"] is False
        assert summary["status"] == "MOCK_ONLY"
        assert summary["flow04"]["silent_lost_chunks"] == 0
        assert (tmp_path / "evidence" / "MANIFEST.sha256").is_file()
        assert all(item["real_probe"] == "not_run" for item in capabilities["capabilities"])

    asyncio.run(scenario())
