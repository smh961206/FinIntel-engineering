"""只读复跑 M0-F08 固定样本，独立区分数据一致性和人工质量指标就绪状态。"""

import argparse
import json
from pathlib import Path
from typing import Any

from finintel_poc04.local_audit import audit
from finintel_poc04.replay_guards import replay
from finintel_poc04.review_pack import check_pack

EVIDENCE = Path(__file__).resolve().parents[3] / "docs/development/poc/POC-04/evidence"


def validate_pack(pack: dict[str, Any], baseline: dict[str, Any]) -> bool:
    for key in ("audio_set_sha256", "extra_manifest_sha256"):
        if not pack.get(key) or pack[key] != baseline[key]:
            raise ValueError("音频或分片清单偏离冻结版本")
    score = pack["combined"]
    if (
        not score
        or pack["audio_count"] != 100
        or pack["asr_originals"] != 100
        or pack["pending_asr"] != 0
        or score["clips"] != 100
        or score["dataset_sha256"] != baseline["combined"]["dataset_sha256"]
    ):
        raise ValueError("百段原稿不完整或内容偏离冻结版本")
    ready = (
        score["first"] == score["second"] == 100
        and not score["missing"]
        and not score["conflicts"]
        and score["status"] == "scored"
    )
    if not ready and (score["cer"] is not None or score["entity_recall"] is not None):
        raise ValueError("缺少独立标注或仲裁，不应输出质量分数")
    return ready and score["cer"] is not None and score["entity_recall"] is not None


def compare(name: str, observed: dict[str, Any]) -> None:
    expected = json.loads((EVIDENCE / name).read_text())
    if json.loads(json.dumps(observed, default=str)) != expected:
        raise ValueError(f"历史回放与冻结记录不符：{name}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-labels", action="store_true")
    args = parser.parse_args()
    pack = check_pack()
    ready = validate_pack(pack, json.loads((EVIDENCE / "review-pack-20261217.json").read_text()))
    guards = replay()
    audit_result = audit()
    compare("offline-guards-20261217.json", guards)
    compare("local-audit-20261217.json", audit_result)
    score = pack["combined"]
    print(
        json.dumps(
            {
                "dataset_sha256": score["dataset_sha256"],
                "clips": score["clips"],
                "first": score["first"],
                "second": score["second"],
                "conflicts": len(score["conflicts"]),
                "metrics_ready": ready,
                "cer": score["cer"],
                "entity_recall": score["entity_recall"],
                "correction_segments": guards["segments"],
                "ocr_checked": guards["ocr_checked"],
                "ocr_blocked": len(guards["ocr_blocked"]),
                "historical_requests": audit_result["requests"],
                "invoice_verified": audit_result["invoice_verified"],
            },
            indent=2,
        )
    )
    if args.require_labels and not ready:
        parser.exit(2, "未完成独立盲听、分歧仲裁或金融实体标注，质量指标不可用。\n")


if __name__ == "__main__":
    main()
