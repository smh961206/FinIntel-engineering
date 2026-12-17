"""仅离线投影上次被拒绝的 PT-002 v1 回执，不发布结果。"""

import json
from typing import Any

from finintel_poc04.correction import ROOT, preview, sha

REF = "poc04-correction-20261217-01"


def project(segment: dict[str, Any]) -> dict[str, Any]:
    """仅还原旧编辑建议；原词和不确定项有包含关系时保留疑义。"""
    uncertain = [term["text"] for term in segment["uncertain_terms"]]
    proposals = []
    for edit in segment["edits"]:
        original = edit["original"]
        proposals.append(
            dict(
                original=original,
                replacement=edit["replacement"],
                reason=edit["reason"],
                uncertain=any(t in original or original in t for t in uncertain),
            )
        )
    return {"segment_ref": segment["segment_ref"], "proposals": proposals}


def main() -> None:
    repo = ROOT.parents[1]
    local = repo / "data/poc04/correction-01" / REF
    evidence = repo / "docs/development/poc/POC-04/evidence/correction-20261217-01.json"
    expected = json.loads(evidence.read_text())
    user = json.loads((local / "config.json").read_text())["inputs"][0]
    _, receipt = (local / "log.jsonl").read_text().splitlines()
    response = json.loads(receipt)["result"]["value"]
    if (
        sha(user) != expected["input_hash"]
        or sha(json.dumps(response, sort_keys=True)) != expected["result_hash"]
    ):
        raise ValueError("与原试验的输入或回执哈希不符")
    (source,) = json.loads(user)["payload"]["segments"]
    (segment,) = response["segments"]
    raw = source["raw_text"]
    result = preview(source["segment_ref"], raw, sha(raw), project(segment))
    (output,) = result["preview"]["segments"]
    print(
        json.dumps(
            dict(
                source=REF,
                mode="offline_projection",
                live_calls=0,
                proposal_count=len(segment["edits"]),
                applied=len(output["edits"]),
                original_preserved=raw == output["corrected_text"],
                review_reasons=[r["reasons"] for r in result["review"]],
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
