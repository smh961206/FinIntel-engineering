import json
import zipfile
from pathlib import Path

import pytest
from reconcile import END, START, reconcile


@pytest.mark.parametrize(
    "fault",
    ["none", "duplicate", "missing", "price", "currency", "count", "period", "cost"],
)
def test_daily_reconciliation(tmp_path: Path, fault: str) -> None:
    path = tmp_path / "bill.zip"
    prefix = f"{START},{END},"
    search = prefix + "tool-search,function_call,0.005,4,synthetic-secret\n"
    amount = search + prefix + "tool-fetch,function_call,0.005,1,synthetic-secret\n"
    cost = prefix + "tool-search,0.020,CNY\n" + prefix + "tool-fetch,0.005,CNY\n"
    if fault == "duplicate":
        amount += search
    elif fault == "missing":
        amount = search
    elif fault == "price":
        amount = amount.replace("0.005", "0.006")
    elif fault == "currency":
        cost = cost.replace("CNY", "USD")
    elif fault == "count":
        amount = amount.replace(",4,", ",5,")
    elif fault == "period":
        cost = cost.replace("+08:00", "+00:00")
    elif fault == "cost":
        cost = cost.replace("0.020", "0.021")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "amount-test.csv",
            "start_time_iso,end_time_iso,name,type,price,amount,api_key\n" + amount,
        )
        z.writestr(
            "cost-test.csv",
            "start_time_iso,end_time_iso,name,cost,currency\n"
            + cost
            + prefix
            + "tools-ocr,0.01,CNY\n",
        )
    if fault == "none":
        result = reconcile(path)
        assert result["total_cny"] == "0.025" and "synthetic-secret" not in json.dumps(
            result
        )
    else:
        with pytest.raises(ValueError, match="费用|用量|账期"):
            reconcile(path)
