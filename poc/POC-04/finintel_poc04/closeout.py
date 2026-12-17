"""ADR-048 本批技术验收，只读本地材料，不写人工评分。"""

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

from finintel_poc04.chart_review import WIDTHS
from finintel_poc04.desk import Desk, Item, clean, label, materials
from finintel_poc04.listening import ROOT, contains, distance, normalize
from finintel_poc04.local_audit import numbers
from finintel_poc04.spot import FOCUS, build

EVIDENCE = ROOT.parents[1] / "docs/development/poc/POC-04/evidence"
BATCH = "9a45648b7cbe2f484f11143eb50f295c6ee9b3a571c0e2e93e0f5ee3d775e2c2"


def require(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(f"验收材料不符：{what}")


def read(name: str) -> dict[str, Any]:
    obj = json.loads((EVIDENCE / f"{name}.json").read_text())
    if not isinstance(obj, dict):
        raise ValueError(name)
    return obj


def check_receipt(raw: bytes, spot: dict[str, Any], page: str) -> None:
    lines = [s.strip() for s in raw.decode().splitlines() if s.strip()]
    require(hashlib.sha256(raw).hexdigest() == spot["export_sha256"], "回执摘要")
    require(spot["page_digest"] == page and lines[2] == page, "页面版本")
    require(
        spot["confirmed"] == list(FOCUS) and lines[5:] == [f"## {k} 确认候选" for k in FOCUS],
        "抽检明细",
    )
    require(
        spot["independent_truth"] is False and spot["corrected"] == spot["uncertain"] == 0,
        "抽检来源",
    )


def audio_stats(pairs: list[tuple[Item, list[str]]]) -> dict[str, int]:
    edits = chars = hits = terms = changed = 0
    for item, values in pairs:
        ref = label(values)
        hyp = normalize(item.hint)
        text = normalize(ref.text)
        changed += item.hint != ref.text
        edits += distance(text, hyp)
        chars += len(text)
        hits += sum(contains(hyp, t) for t in ref.entities)
        terms += len(ref.entities)
    return dict(
        clips=len(pairs), changed=changed, edits=edits, characters=chars, hits=hits, terms=terms
    )


def audit() -> dict[str, Any]:
    folder = ROOT / "codex-review-v1"
    require(hashlib.sha256((folder / "state.json").read_bytes()).hexdigest() == BATCH, "机器稿版本")
    d = Desk(materials(), folder)
    spot = read("spot-20261217")
    with tempfile.NamedTemporaryFile(dir=folder) as f:
        page = Path(f.name)
        build(d, page, "")
        version = page.read_text().split('<main id="')[1].split('"')[0]
    raw = (folder / "抽检回执-1298959f72e0.md").read_bytes()
    check_receipt(raw, spot, version)
    audio = {}
    charts = {"images": 0, "fields": 0, "OCR": 0, "Vision": 0}
    for g, items in d.groups.items():
        pairs = []
        for i in items:
            values = clean(
                d.get(g, 0, i).model_copy(update={"status": "done"}), WIDTHS.get(i.key, 0)
            ).values
            if g != "chart":
                pairs.append((i, values))
                continue
            charts["images"] += 1
            charts["fields"] += len(values) // 2
            for name, source in zip(("OCR", "Vision"), i.readings, strict=True):
                found = numbers(source)
                charts[name] += sum(v in found for v in values[::2])
        if pairs:
            audio[g] = audio_stats(pairs)
    require(audio["blind"]["clips"] == 60 and audio["assist"]["clips"] == 40, "音频")
    require(charts["images"] == 12 and charts["fields"] == 32, "图表")
    require(read("stage-b-20261217")["status"] == "REAL_PROBE_PASSED", "真实探针")
    bill = read("billing-20261217-02")
    require(
        bill["local_requests"] == bill["billed_requests"] == 176
        and len(bill["services"]) == 3
        and all(s["aggregate_match"] is True for s in bill["services"].values()),
        "日账单",
    )
    flow = read("flow04-real-20261217")
    require(
        flow["requests"] == flow["normalized_matches"] == 10
        and flow["five_in_flight"] is True
        and flow["metrics"]["total_ms"]["p95"] <= 90000
        and flow["unknown_cny"] == "0",
        "五路回放",
    )
    v3 = read("correction-v3-20261217-01")
    require(v3["requests"] == len(v3["calls"]) == 12 and v3["unknown_cny"] == "0", "校对探针")
    return dict(
        scope="POC-04/ADR-048",
        codex_sha256=BATCH,
        review_credit=112,
        human_confirmed_subset=len(FOCUS),
        independent_truth=False,
        release_quality_passed=False,
        asr_against_codex=audio,
        numeric_presence=charts,
        requests=bill["billed_requests"],
        daily_cny=bill["billed_cny"],
        flow_p95_ms=flow["metrics"]["total_ms"]["p95"],
        v3_applied=v3["applied"],
    )


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
