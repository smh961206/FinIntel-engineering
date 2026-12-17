"""只读核对 2026-12-17 的独立 Search / Fetch 日汇总；不提取原始文件。"""

import csv
import io
import json
import sys
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from budget import WEB_PRICE

DAY = "2026-12-17"
START = DAY + "T00:00:00+08:00"
END = "2026-12-18T00:00:00+08:00"
LEDGER = (
    Path(__file__).resolve().parents[2]
    / "docs/development/poc/POC-07/deepseek-20261217.jsonl"
)


def reconcile(archive: Path) -> dict[str, object]:
    usage: dict[str, tuple[int, Decimal]] = {}
    costs: dict[str, Decimal] = {}
    with zipfile.ZipFile(archive) as z:
        for kind in ("cost", "amount"):
            files = [
                f
                for f in z.infolist()
                if f.filename.startswith(kind + "-") and f.filename.endswith(".csv")
            ]
            if len(files) != 1 or files[0].file_size > 8_000_000:
                raise ValueError("账单文件数量或大小异常")
            with z.open(files[0]) as raw:
                for row in csv.DictReader(
                    io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
                ):
                    service = row["name"]
                    if (
                        service not in {"tool-search", "tool-fetch"}
                        or row["start_time_iso"][:10] != DAY
                    ):
                        continue
                    if row["start_time_iso"] != START or row["end_time_iso"] != END:
                        raise ValueError("账期不符")
                    if kind == "amount":
                        if (
                            service in usage
                            or row["type"] != "function_call"
                            or not row["amount"].isdecimal()
                        ):
                            raise ValueError("用量重复或单位不符")
                        usage[service] = (int(row["amount"]), Decimal(row["price"]))
                    else:
                        if service in costs or row["currency"] != "CNY":
                            raise ValueError("费用重复或币种不符")
                        costs[service] = Decimal(row["cost"])
    local = [json.loads(line) for line in LEDGER.read_text().splitlines()]
    result: dict[str, object] = {
        "day": DAY,
        "timezone": "Asia/Shanghai",
        "scope": "daily_aggregate",
        "request_ids_available": False,
    }
    for kind in ("search", "fetch"):
        service = "tool-" + kind
        if service not in usage or service not in costs:
            raise ValueError("缺费用或用量")
        rows = [r for r in local if r["event"] == "response" and r["kind"] == kind]
        count, price = usage[service]
        if not rows or any(
            r["http"] != 200
            or datetime.fromisoformat(r["at"])
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .date()
            .isoformat()
            != DAY
            for r in rows
        ):
            raise ValueError("本地回执异常")
        if (
            count != len(rows)
            or len({r["sample"] for r in rows}) != count
            or price != WEB_PRICE
            or count * price != costs[service]
            or sum(Decimal(r["cny"]) for r in rows) != costs[service]
        ):
            raise ValueError("用量、单价或费用不匹配")
        result[service] = {
            "local_calls": len(rows),
            "billed_calls": count,
            "unit_cny": str(price),
            "cost_cny": format(costs[service], ".3f"),
        }
    result["total_cny"] = format(sum(costs.values()), ".3f")
    return result


if __name__ == "__main__":
    print(json.dumps(reconcile(Path(sys.argv[1])), indent=2))
