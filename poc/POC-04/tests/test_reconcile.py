import json
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest
from finintel_poc04.reconcile import ASR, FLASH, OCR, reconcile

LOCAL = {
    ASR: Counter(requests=2, seconds=60),
    OCR: Counter(requests=1, pages=1),
    FLASH: Counter(requests=1, input_tokens=7, output_tokens=5),
}


def invoice(tmp_path: Path, change: str = "") -> Path:
    p = tmp_path / "sample.zip"
    prefix = "2026-12-17T00:00:00+08:00,2026-12-18T00:00:00+08:00,"
    header = "start_time_iso,end_time_iso,name,"
    with zipfile.ZipFile(p, "w") as z:
        costs = [ASR + ",Paid,0.03,CNY", OCR + ",Paid,0.01,CNY", FLASH + ",Paid,0.034,CNY"]
        if change == "cost":
            costs[0] = ASR + ",Paid,0.04,CNY"
        z.writestr(
            "cost-test.csv",
            header + "wallet_type,cost,currency\n" + "".join(prefix + x + "\n" for x in costs),
        )
        amounts = [k + ",request_count,,1" for k in LOCAL] + [
            ASR + ",function_call,0.001,30",
            OCR + ",function_call,0.01,1",
            FLASH + ",input_cache_miss_tokens,0.002,3",
            FLASH + ",input_cache_hit_tokens,0.00075,4",
            FLASH + ",output_tokens,0.005,5",
        ]
        if change == "duplicate":
            amounts.append(amounts[0])
        if change == "missing":
            amounts.pop()
        z.writestr(
            "amount-test.csv",
            header
            + "type,price,amount,api_key\n"
            + "".join(prefix + x + ",private-field\n" for x in amounts),
        )
    return p


def test_day_is_not_request_evidence(tmp_path: Path) -> None:
    data = reconcile(invoice(tmp_path), LOCAL)
    assert data["billed_cny"] == "0.074"
    assert data["services"][FLASH]["aggregate_match"]
    assert not data["services"][ASR]["aggregate_match"]
    assert not data["request_level_verified"]
    assert data["asr_delta_at_export_rate_cny"] == Decimal("0.03")
    assert "private-field" not in json.dumps(data, default=str)


@pytest.mark.parametrize("change", ["cost", "duplicate", "missing"])
def test_invalid_daily_export(tmp_path: Path, change: str) -> None:
    with pytest.raises(ValueError, match="用量"):
        reconcile(invoice(tmp_path, change), LOCAL)
