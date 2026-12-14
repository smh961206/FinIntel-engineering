from __future__ import annotations

import os
from pathlib import Path

import pytest
from finintel_poc04.live_probe import _read_key, main


def test_paid_probe_is_blocked_without_explicit_environment_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POC04_ENABLE_PAID_CALLS", raising=False)

    with pytest.raises(SystemExit, match="POC04_ENABLE_PAID_CALLS"):
        main(
            [
                "--approval-reference",
                "approval",
                "--run-cap-cny",
                "1",
                "--daily-cap-cny",
                "1",
                "--monthly-cap-cny",
                "1",
                "--max-requests",
                "4",
                "--api-key-file",
                "/does/not/matter",
                "--audio",
                "/does/not/matter.wav",
                "--image",
                "/does/not/matter.png",
                "--output",
                "/does/not/matter-output",
            ]
        )


def test_api_key_file_must_be_owner_only(tmp_path: Path) -> None:
    key_file = tmp_path / "deepseek.key"
    key_file.write_text("unit-test-key\n")
    os.chmod(key_file, 0o644)

    with pytest.raises(ValueError, match="group/world"):
        _read_key(key_file)

    os.chmod(key_file, 0o600)
    assert _read_key(key_file).get_secret_value() == "unit-test-key"
