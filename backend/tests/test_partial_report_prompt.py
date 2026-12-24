import pytest

from finintel.timeline.partial_report import LEGACY_PROMPT_CODE, PROMPT_CODE, _prompt_code


def test_partial_report_prompt_code_keeps_frozen_legacy_tasks() -> None:
    assert _prompt_code(f"{PROMPT_CODE}:1.0.0:live-partial-offline-v1") == PROMPT_CODE
    assert _prompt_code(f"{LEGACY_PROMPT_CODE}:1.0.0:live-partial-offline-v1") == LEGACY_PROMPT_CODE
    with pytest.raises(ValueError, match="提示词版本不可用"):
        _prompt_code("PT-999:1.0.0:live-partial-offline-v1")
