from decimal import Decimal

import pytest
from finintel_poc04.listening import ROUNDS, digest, form, read_labels
from finintel_poc04.local_audit import charge, numbers
from finintel_poc04.review_pack import PendingAudio


def test_targets_do_not_drop_precision_or_sign() -> None:
    assert numbers("−8,632.30，代码 002475；＋10.23；4043") == {
        "-8632.30",
        "002475",
        "10.23",
        "4043",
    }
    assert "129.43" not in numbers("129.47")
    assert "4043.00" not in numbers("4043")


def test_dupe_and_unmatched_receipts() -> None:
    ids: set[str] = set()
    result = {"request_id": "fake", "duration_ms": 30000}
    with pytest.raises(ValueError, match="不匹配"):
        charge(result, "wrong", ids)
    expected = digest("fake")[:16]
    assert charge(result, expected, ids) == Decimal("0.0065")
    with pytest.raises(ValueError, match="重复"):
        charge(result, expected, ids)


def test_pending_audio_has_no_fabricated_hypothesis() -> None:
    clips = [PendingAudio("C1-002", "extra40/audio/C1-002.wav")]
    for name in ROUNDS:
        template = form(clips, name)
        assert not read_labels(template, clips, name)
        filled = template.replace("| | |", "|市场|无|")
        assert read_labels(filled, clips, name)["C1-002"].text == "市场"
        with pytest.raises(ValueError, match="链接"):
            read_labels(filled.replace("002.wav", "003.wav"), clips, name)
