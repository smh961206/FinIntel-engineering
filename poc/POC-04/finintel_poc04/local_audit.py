"""按冻结的价格快照复算历史请求，并按图核查固定读数。无外部调用。"""

import json
import re
import unicodedata
from decimal import Decimal
from typing import Any

from finintel_poc04.audio import sha256_file
from finintel_poc04.contracts import load_contract
from finintel_poc04.listening import ROOT, digest
from finintel_poc04.live_probe import CONTRACT

EVIDENCE = ROOT.parents[1] / "docs/development/poc/POC-04/evidence"
PRICE = load_contract(CONTRACT).price
BATCHES = {
    "stage-c-20261217": 26,
    "stage-c-20261217-02": 59,
    "stage-c-20261217-03": 12,
    "correction-20261217-01": 1,
    "correction-v2-20261217-01": 12,
    "correction-v3-20261217-01": 12,
    "extra40-20261217": 40,
}
SAFE = (
    "4650fccf96a0a7db6443c16d9d765d2f7eac2735d91ca0dd145e2d460b622524",
    "34108a460ec955127e884f68bcc1c1786d1aa30f934a802a27aa688b547666aa",
)
TARGETS = (
    "3995.18 3741.11 3455.04",
    "3.863 4.683 4.262 4.94 3.841",
    "47.23 0.57 -0.63",
    "4190.87 3815.84 4015.75",
    "129.43",
    "996 1354",
    "-8632.30 -55631.75",
    "688396 44.5 9629",
    "002475 86.80 60.95",
    "10.23 -145.58 -147.40",
    "-3734.44 -6955.31 -10689.75",
    "4043.00",
)


def numbers(text: str) -> set[str]:
    s = unicodedata.normalize("NFKC", text).replace("−", "-")
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)
    s = re.sub(r"-\s+(?=\d)", "-", s)
    return set(re.findall(r"(?<![.\d+-])[+-]?\d+(?:\.\d+)?", s.replace("+", " ")))


def charge(result: dict[str, Any], expected: str, ids: set[str]) -> Decimal:
    short = digest(result["request_id"])[:16]
    if short != expected or short in ids:
        raise ValueError("回执编号重复或不匹配")
    ids.add(short)
    if "duration_ms" in result:
        return PRICE.asr_cost(result["duration_ms"])
    if "pages" in result:
        return PRICE.ocr_cost(len(result["pages"]))
    usage = result["usage"]
    return PRICE.chat_cost(input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"])


def charts(folder: str, records: dict[str, Any]) -> dict[str, Any]:
    base = ROOT / folder
    images = json.loads((base / "manifest.json").read_text())["images"]
    first = folder == "real-01"
    targets = TARGETS[:2] if first else TARGETS[2:]
    rows = {}
    for i, (img, values) in enumerate(zip(images, targets, strict=True), 1):
        path = base / f"safe-{i}.png" if first else base / "inputs" / f"{i:02}.png"
        if sha256_file(path) != (SAFE[i - 1] if first else img["sha256"]):
            raise ValueError("图片摘要不符")
        texts = {
            "ocr": "\n".join(p["text"] for p in records[f"ocr-{i}"]["pages"]),
            "vision": records[f"vision-{i}"]["text"],
            "json": " ".join(records[f"json-{i}"]["value"].values()),
        }
        rows[f"{folder}/{i}"] = {
            k: [v in numbers(text) for v in values.split()] for k, text in texts.items()
        }
    return rows


def audit(ids: set[str] | None = None) -> dict[str, Any]:
    if ids is None:
        ids = set()
    totals = {}
    checks = {}
    smoke = json.loads((EVIDENCE / "stage-b-20261217.json").read_text())
    local = json.loads((ROOT / "poc04-smoke-20261217-01/live-probe.json").read_text())
    ledger = local["ledger"]
    if ledger != smoke["ledger"] or Decimal(ledger["unknown"]) or len(ledger["reservations"]) != 4:
        raise ValueError("冒烟记录不一致")
    subtotal = Decimal(0)
    for item in ledger["reservations"]:
        key = item["request_key"].split(":")[-1]
        cost = charge(local["results"][key], smoke["results"][key]["id_hash"], ids)
        if item["state"] != "settled" or cost != Decimal(item["actual_estimate"]):
            raise ValueError("冒烟费用不符")
        subtotal += cost
    if subtotal != Decimal(ledger["spent_estimate"]):
        raise ValueError("冒烟小计不符")
    totals["smoke"] = subtotal
    for name, n in BATCHES.items():
        summary = json.loads((EVIDENCE / f"{name}.json").read_text())
        ref = summary["ref"]
        folder = "correction-01" if name.startswith("correction") else f"real-{ref[-2:]}"
        if name.startswith("extra40"):
            folder = "extra40"
        lines = (ROOT / folder / ref / "log.jsonl").read_text().splitlines()
        if len(lines) != 2 * n:
            raise ValueError("请求和回执数量不符")
        records = {}
        subtotal = Decimal(0)
        for j, (a, b, c) in enumerate(
            zip(lines[::2], lines[1::2], summary.get("calls", [summary]), strict=True), 1
        ):
            request, event = json.loads(a), json.loads(b)
            key = event["key"]
            cost = charge(event["result"], c["id_hash"], ids)
            subtotal += cost
            if "text_hash" in c and digest(event["result"]["text"]) != c["text_hash"]:
                raise ValueError("识别稿摘要不匹配")
            if (
                key != request["key"]
                or key != c.get("key", key)
                or key in records
                or j != event["count"]
                or Decimal(event["unknown"])
                or Decimal(event["spent"]) != subtotal
                or cost != Decimal(event["cost"])
                or cost != Decimal(c.get("cost", summary["estimated_cny"]))
            ):
                raise ValueError(f"{name} 第 {j} 笔不符")
            records[key] = event["result"]
        if subtotal != Decimal(summary["estimated_cny"]):
            raise ValueError("小计不符")
        totals[name] = subtotal
        if folder in {"real-01", "real-02"}:
            checks.update(charts(folder, records))
    return dict(
        requests=len(ids),
        price_snapshot=PRICE.pricing_date,
        batches=totals,
        estimate_cny=sum(totals.values()),
        invoice_verified=False,
        targets=sum(len(v.split()) for v in TARGETS),
        hits={k: sum(sum(row[k]) for row in checks.values()) for k in ("ocr", "vision", "json")},
        checks=checks,
    )


if __name__ == "__main__":
    print(json.dumps(audit(), default=str, indent=2))
