"""验收口径和抽检回执防误用。"""

from hashlib import sha256
from pathlib import Path

import pytest
from finintel_poc04.closeout import audio_stats, check_receipt
from finintel_poc04.desk import Item
from finintel_poc04.spot import FOCUS


def test_candidate_difference() -> None:
    item = Item("sample", Path("unused"), "", "航科")
    assert audio_stats([(item, ["恒科", "恒科"])]) == dict(
        clips=1, changed=1, edits=1, characters=2, hits=0, terms=1
    )


def test_reject_wrong_source_and_duplicate() -> None:
    raw = ("标题\n说明\n版本\n时间\n汇总\n" + "\n".join(f"## {k} 确认候选" for k in FOCUS)).encode()
    spot = dict(
        export_sha256=sha256(raw).hexdigest(),
        confirmed=list(FOCUS),
        page_digest="版本",
        independent_truth=False,
        corrected=0,
        uncertain=0,
    )
    check_receipt(raw, spot, "版本")
    with pytest.raises(ValueError, match="来源"):
        check_receipt(raw, {**spot, "independent_truth": True}, "版本")
    with pytest.raises(ValueError, match="页面"):
        check_receipt(raw, spot, "旧版本")
    bad = raw + b"\n" + raw.splitlines()[-1]
    with pytest.raises(ValueError, match="明细"):
        check_receipt(bad, {**spot, "export_sha256": sha256(bad).hexdigest()}, "版本")
