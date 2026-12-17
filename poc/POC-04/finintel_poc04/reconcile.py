"""POC-04 只读核对 2026-12-17 的费用与用量日汇总，不解压或输出账户信息。"""

import argparse
import csv
import io
import json
import math
import zipfile
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from finintel_poc04.flow_audit import verify
from finintel_poc04.listening import ROOT
from finintel_poc04.local_audit import BATCHES, EVIDENCE

DAY = "2026-12-17"
TZ = ZoneInfo("Asia/Shanghai")
FLASH = "deepseek-flash"
OCR = "tools-ocr"
ASR = "asr"
FIELDS = {
    FLASH: {"input_cache_hit_tokens", "input_cache_miss_tokens", "output_tokens"},
    OCR: {"function_call"},
    ASR: {"function_call"},
}


def local_usage() -> dict[str, Counter[str]]:
    verified = verify()
    counts: dict[str, Counter[str]] = {k: Counter() for k in FIELDS}

    def add(start: datetime, r: dict[str, Any]) -> None:
        if not start.tzinfo or start.astimezone(TZ).date().isoformat() != DAY:
            raise ValueError("本地请求不在对账日")
        if "duration_ms" in r:
            name = ASR
            counts[name]["seconds"] += math.ceil(r["duration_ms"] / 1000)
        elif "pages" in r:
            name = OCR
            counts[name]["pages"] += len(r["pages"])
        else:
            name = FLASH
            for field in ("input_tokens", "output_tokens"):
                counts[name][field] += r["usage"][field]
        counts[name]["requests"] += 1

    smoke = json.loads((ROOT / "poc04-smoke-20261217-01/live-probe.json").read_text())
    for result in smoke["results"].values():
        add(datetime.strptime(smoke["run_id"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), result)
    for batch in BATCHES:
        ref = json.loads((EVIDENCE / f"{batch}.json").read_text())["ref"]
        folder = "correction-01" if batch.startswith("correction") else f"real-{ref[-2:]}"
        if batch.startswith("extra40"):
            folder = "extra40"
        lines = (ROOT / folder / ref / "log.jsonl").read_text().splitlines()
        for a, b in zip(lines[::2], lines[1::2], strict=True):
            add(datetime.fromisoformat(json.loads(a)["start"]), json.loads(b)["result"])
    for call in verified["calls"]:
        add(datetime.fromisoformat(call["start"]), {"duration_ms": 30000})
    if sum(c["requests"] for c in counts.values()) != verified["cumulative_requests"]:
        raise ValueError("本地数量不符")
    return counts


def reconcile(path: Path, local: dict[str, Counter[str]]) -> dict[str, Any]:
    costs: dict[str, Decimal] = {}
    usage: dict[str, dict[str, int]] = {name: {} for name in FIELDS}
    rates: dict[str, dict[str, Decimal]] = {name: {} for name in FIELDS}
    with zipfile.ZipFile(path) as z:
        for kind in ("cost", "amount"):
            entries = [
                x
                for x in z.infolist()
                if x.filename.startswith(kind + "-") and x.filename.endswith(".csv")
            ]
            if len(entries) != 1 or entries[0].file_size > 8_000_000:
                raise ValueError("账单文件数量或大小不符")
            with z.open(entries[0]) as raw:
                for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
                    if row["start_time_iso"][:10] != DAY:
                        continue
                    if (
                        row["start_time_iso"] != DAY + "T00:00:00+08:00"
                        or row["end_time_iso"] != "2026-12-18T00:00:00+08:00"
                    ):
                        raise ValueError("账单时区或周期不符")
                    name = row["name"]
                    if name not in FIELDS:
                        raise ValueError("存在未纳入范围的服务")
                    if kind == "cost":
                        cost = Decimal(row["cost"])
                        if (
                            row["currency"] != "CNY"
                            or row["wallet_type"] != "Paid"
                            or name in costs
                            or not cost.is_finite()
                            or cost < 0
                        ):
                            raise ValueError("费用行不唯一或计费口径不符")
                        costs[name] = cost
                        continue
                    field = row["type"]
                    if (
                        field in usage[name]
                        or field not in FIELDS[name] | {"request_count"}
                        or not row["amount"].isdecimal()
                    ):
                        raise ValueError("用量行重复或无效，需单独核实归属")
                    usage[name][field] = int(row["amount"])
                    if field != "request_count":
                        price = Decimal(row["price"])
                        if not price.is_finite() or price < 0:
                            raise ValueError("单价无效")
                        rates[name][field] = price
    results = {}
    for name, fields in FIELDS.items():
        u = usage[name]
        if name not in costs or set(u) != fields | {"request_count"}:
            raise ValueError("费用或用量不全")
        if sum(rates[name][k] * u[k] for k in fields) != costs[name]:
            raise ValueError("用量乘单价与费用不一致")
        units = {"requests": u["request_count"]}
        if name == FLASH:
            units.update(
                input_tokens=u["input_cache_hit_tokens"] + u["input_cache_miss_tokens"],
                output_tokens=u["output_tokens"],
            )
        else:
            units["seconds" if name == ASR else "pages"] = u["function_call"]
        delta = {k: local[name][k] - v for k, v in units.items()}
        results[name] = dict(
            local=local[name],
            billed=units,
            local_minus_billed=delta,
            cost_cny=format(costs[name].normalize(), "f"),
            unit_prices=rates[name],
            raw_units=u,
            aggregate_match=not any(delta.values()),
        )
    seconds = local[ASR]["seconds"] - usage[ASR]["function_call"]
    return dict(
        day=DAY,
        scope="Asia/Shanghai",
        request_level_verified=False,
        local_requests=sum(c["requests"] for c in local.values()),
        billed_requests=sum(u["request_count"] for u in usage.values()),
        billed_cny=format(sum(costs.values(), Decimal(0)).normalize(), "f"),
        asr_delta_at_export_rate_cny=seconds * rates[ASR]["function_call"],
        services=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(reconcile(parser.parse_args().archive, local_usage()), indent=2, default=str))
