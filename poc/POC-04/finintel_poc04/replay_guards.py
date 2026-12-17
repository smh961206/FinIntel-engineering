"""只读回放 V3 和两批 OCR，标准输出只含计数、样本编号和原因。"""

import json
from typing import Any

from finintel_poc04.compare_correction import verified_results
from finintel_poc04.context_v3 import prepare
from finintel_poc04.correction import ROOT as PROJECT
from finintel_poc04.correction import sha
from finintel_poc04.listening import ROOT
from finintel_poc04.models import OcrResult


def replay_ocr(batch: str) -> dict[str, tuple[str, ...]]:
    suffix = "" if batch == "01" else "-02"
    evidence = (
        PROJECT.parents[1] / f"docs/development/poc/POC-04/evidence/stage-c-20261217{suffix}.json"
    )
    report = json.loads(evidence.read_text())
    hashes = {c["key"]: c["id_hash"] for c in report["calls"] if c["key"].startswith("ocr-")}
    log = ROOT / f"real-{batch}" / f"poc04-real-20261217-{batch}" / "log.jsonl"
    issues = {}
    for line in log.read_text().splitlines():
        event = json.loads(line)
        key = event["key"]
        if not key.startswith("ocr-") or "result" not in event:
            continue
        result = OcrResult.model_validate(event["result"])
        if key in issues or sha(result.request_id)[:16] != hashes.get(key):
            raise ValueError("OCR 请求重复或编号摘要不符")
        issues[key] = result.issues
    if issues.keys() != hashes.keys() or len(issues) != (2 if batch == "01" else 10):
        raise ValueError("OCR 回执缺失")
    return {f"{batch}/{k}": v for k, v in issues.items()}


def replay() -> dict[str, Any]:
    results = list(verified_results(ROOT / "correction-01", "v3", prepare(ROOT)))
    boundaries = [
        (r["preview"]["segments"][0]["segment_ref"], reason)
        for r in results
        for item in r["review"]
        for reason in item["reasons"]
        if reason in {"previous_duplicate", "next_duplicate"}
    ]
    ocr = replay_ocr("01") | replay_ocr("02")
    return dict(
        segments=len(results),
        review=sum(len(r["review"]) for r in results),
        applied=sum(len(r["applied_reviews"]) for r in results),
        boundary_flags=boundaries,
        ocr_checked=len(ocr),
        ocr_blocked={k: v for k, v in ocr.items() if v},
    )


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
