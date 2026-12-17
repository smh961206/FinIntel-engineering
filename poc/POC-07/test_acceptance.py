"""用脱敏回执复核 POC-07，不重放真实请求或推断已删去的原始值。"""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2] / "docs/development/poc/POC-07"


def responses(stem: str) -> list[dict[str, Any]]:
    path = ROOT / f"{stem}-20261217.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [r for r in rows if r["event"] == "response"]


def test_actual_daily_billing_and_citation_scope() -> None:
    bill = json.loads((ROOT / "billing-20261217.json").read_text())
    calls = responses("deepseek")
    assert bill["scope"] == "daily_aggregate" and not bill["request_ids_available"]
    total = Decimal(0)
    for kind, count in (("search", 4), ("fetch", 1)):
        selected = [r for r in calls if r["kind"] == kind]
        charge = bill["tool-" + kind]
        assert len(selected) == count == charge["local_calls"] == charge["billed_calls"]
        cost = sum(Decimal(r["cny"]) for r in selected)
        assert (
            cost == Decimal(charge["cost_cny"]) == count * Decimal(charge["unit_cny"])
        )
        total += cost
    assert total == Decimal(bill["total_cny"]) == Decimal("0.025") < Decimal("0.04")
    (fetched,) = [r for r in calls if r["kind"] == "fetch"]
    (origin,) = [
        r for r in calls if r["kind"] == "search" and r["sample"] == fetched["sample"]
    ]
    assert origin["source"].startswith("https://www.stats.gov.cn/")
    assert fetched["title_present"] and fetched["chars"] > origin["snippet_chars"] > 0
    # 同一搜索条目及其正文只能对应一个已抓取来源。
    assert len({r["sample"] for r in calls if r["kind"] == "fetch"}) == 1


def test_real_receipts_do_not_establish_historical_amounts() -> None:
    for stem, count in (
        ("hithink-disclosure", 3),
        ("tushare", 3),
        ("longbridge-reports", 4),
    ):
        reports = [
            r
            for r in responses(stem)
            if r["op"]
            in {
                "income",
                "balance",
                "balancesheet",
                "cashflow",
                "annual",
                "interim_or_quarter",
            }
        ]
        assert len(reports) == count
        for report in reports:
            checks = report["checks"]
            if stem == "hithink-disclosure":
                assert checks["after_cutoff"] and not checks["disclosed_by_cutoff"]
            elif stem == "tushare":
                assert checks["actual_in_window"] and "revision" not in checks
            else:
                assert checks["complete"]
                for kind in ("IS", "BS", "CF"):
                    assert (
                        not checks[kind]["published"] and not checks[kind]["revision"]
                    )
