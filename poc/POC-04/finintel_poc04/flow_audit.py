"""按分片编号关联乱序回执，核验本次五路实测的音频、并发区间与费用。"""

import json
import math
import statistics
from decimal import Decimal
from typing import Any

from finintel_poc04.flow_probe import sources
from finintel_poc04.listening import ROOT, digest, normalize
from finintel_poc04.local_audit import PRICE, audit, charge
from finintel_poc04.models import AsrResult

REF = "poc04-flow04-20261217-01"


def summarize(calls: list[dict[str, Any]]) -> dict[str, Any]:
    if len(calls) != 10 or {(c["channel"], c["seq"]) for c in calls} != {
        (ch, s) for ch in range(1, 6) for s in range(2)
    }:
        raise ValueError("缺片或重复")
    overlap = []
    for seq in range(2):
        rows = [c for c in calls if c["seq"] == seq]
        overlap.append(max(0, min(c["end_ms"] for c in rows) - max(c["start_ms"] for c in rows)))
    metrics = {}
    for name in ("seal_latency_ms", "queue_ms", "asr_ms", "total_ms"):
        samples = sorted(c[name] for c in calls)
        if samples[0] < 0:
            raise ValueError("计时顺序异常")
        metrics[name] = dict(
            p50=statistics.median(samples), p95=samples[math.ceil(0.95 * len(samples)) - 1]
        )
    return dict(
        overlap_ms=overlap,
        metrics=metrics,
        within_90s=metrics["total_ms"]["p95"] <= 90000,
        five_in_flight=all(overlap),
    )


def verify() -> dict[str, Any]:
    ids: set[str] = set()
    history = audit(ids)
    events = [
        json.loads(line)
        for line in (ROOT / "flow04" / (REF + "-prepared") / "log.jsonl").read_text().splitlines()
    ]
    if len(events) != 21 or not events[-1].get("final"):
        raise ValueError("记录未完成，禁止重发")
    pairs = sources()
    start = {}
    calls = []
    cost = Decimal(0)
    for event in events[:-1]:
        k = event["key"]
        if "start" in event:
            if k in start or Decimal(event["reserve"]) != PRICE.asr_cost(30000):
                raise ValueError("重复或预留异常")
            start[k] = event
            continue
        s = start.pop(k)
        ch, seq = s["channel"], s["seq"]
        clip = pairs[ch - 1][seq]
        r = AsrResult.model_validate(event["result"])
        if (
            k != clip.key
            or r.source_sha256 != clip.result.source_sha256
            or r.duration_ms != 30000
            or not r.text.strip()
        ):
            raise ValueError("回执或原音不匹配")
        short = digest(r.request_id)[:16]
        amount = charge(event["result"], short, ids)
        cost += amount
        if (
            Decimal(event["unknown"])
            or Decimal(event["spent"]) != cost
            or Decimal(event["cost"]) != amount
        ):
            raise ValueError("分片费用不符")
        calls.append(
            dict(
                key=k,
                channel=ch,
                seq=seq,
                id_hash=short,
                text_hash=digest(r.text),
                normalized_match=normalize(clip.result.text) == normalize(r.text),
                start=s["start"],
                start_ms=s["start_ms"],
                end_ms=event["end_ms"],
                seal_latency_ms=s["sealed_ms"] - s["origin_ms"],
                queue_ms=s["start_ms"] - s["sealed_ms"],
                asr_ms=r.elapsed_ms,
                total_ms=event["end_ms"] - s["origin_ms"],
                cost=str(amount),
            )
        )
    last = events[-1]
    if (
        start
        or last["recorded"] != 10
        or last["count"] != 10
        or Decimal(last["unknown"])
        or cost != Decimal(last["spent"])
    ):
        raise ValueError("账本未闭合")
    return dict(
        ref=REF,
        estimated_cny=str(cost),
        unknown_cny=last["unknown"],
        requests=len(calls),
        cumulative_requests=len(ids),
        cumulative_estimate_cny=str(history["estimate_cny"] + cost),
        invoice_verified=False,
        normalized_matches=sum(c["normalized_match"] for c in calls),
        **summarize(calls),
        calls=calls,
    )


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
