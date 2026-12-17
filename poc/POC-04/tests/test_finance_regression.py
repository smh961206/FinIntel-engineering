from typing import Any

import pytest
from finintel_poc04.finance_regression import validate_pack


def pack() -> dict[str, Any]:
    return dict(
        audio_set_sha256="audio",
        extra_manifest_sha256="manifest",
        audio_count=100,
        asr_originals=100,
        pending_asr=0,
        combined=dict(
            clips=100,
            dataset_sha256="dataset",
            first=100,
            second=100,
            missing=[],
            conflicts=[],
            status="scored",
            cer=0,
            entity_recall=1,
        ),
    )


def test_complete_zero_error_is_valid() -> None:
    assert validate_pack(pack(), pack())


@pytest.mark.parametrize(
    "change", [{"first": 99}, {"second": 99}, {"conflicts": ["a"]}, {"missing": ["b"]}]
)
def test_unfinished_review_never_produces_scores(change: dict[str, Any]) -> None:
    current = pack()
    current["combined"].update(change)
    with pytest.raises(ValueError, match="质量分数"):
        validate_pack(current, pack())
    current["combined"].update(cer=None, entity_recall=None, status="pending_review")
    assert not validate_pack(current, pack())


def test_drift_or_missing_receipts_rejected() -> None:
    current = pack()
    current["combined"]["dataset_sha256"] = "changed"
    with pytest.raises(ValueError, match="原稿"):
        validate_pack(current, pack())
    with pytest.raises(ValueError, match="清单"):
        validate_pack(dict(pack(), audio_set_sha256="changed"), pack())
    with pytest.raises(ValueError, match="原稿"):
        validate_pack(dict(pack(), pending_asr=1), pack())
