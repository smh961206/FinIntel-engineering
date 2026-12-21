"""离线复演三种 ASR 路由。仅选择已有结果，不导入外部调用或写库模块。"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from whisper_compare import clean, read_lines

MODES = ("local-only", "local-first", "cloud-only")


def risk(item: dict[str, Any]) -> str | None:
    """探索性阈值，只看本地证据。即使没有命中也不能证明文本准确。"""
    text = clean(item["text"])
    words = item["words"]
    if not text or not words:
        return "无文本或词时间"
    if re.search(r"(.{1,8})\1{5,}", text):
        return "连续重复"
    if words[0]["start"] > 15:
        return "首词过晚"
    probabilities = [float(w["probability"]) for w in words]
    if (
        not all(0 <= p <= 1 for p in probabilities)
        or math.fsum(probabilities) / len(words) < 0.80
    ):
        return "词置信度偏低"
    return None


def choose(mode: str, reason: str | None, *, allow_cloud: bool) -> str:
    if mode not in MODES:
        raise ValueError("未知路由")
    if mode != "cloud-only" and reason is None:
        return "local"
    if mode != "local-only" and allow_cloud:
        return "cloud"
    return "review"


def replay(folder: Path, mode: str, *, allow_cloud: bool) -> list[dict[str, Any]]:
    rows = []
    archive = {}
    if allow_cloud and mode != "local-only":
        for source in read_lines(folder / "cloud.jsonl"):
            if source["seq"] in archive:
                raise ValueError("云端分片重复")
            archive[source["seq"]] = source
    for path in sorted(folder.glob("1-*.json")):
        item = json.loads(path.read_text())
        seq = item["seq"]
        if path.name != f"1-{seq:03d}.json":
            raise ValueError("分片错位")
        reason = risk(item)
        route = choose(mode, reason, allow_cloud=allow_cloud)
        text = None
        if route == "local":
            text = item["text"]
        elif route == "cloud":
            if seq not in archive or archive[seq]["sha"] != item["sha"]:
                raise ValueError("云端分片来源不一致")
            text = archive[seq]["text"]
        rows.append({"seq": seq, "source": route, "local_risk": reason, "text": text})
    if not rows:
        raise ValueError("无本地评测记录")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--allow-archived-cloud", action="store_true")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    rows = replay(args.folder, args.mode, allow_cloud=args.allow_archived_cloud)
    print(
        json.dumps(
            rows if args.details else Counter(r["source"] for r in rows),
            ensure_ascii=False,
        )
    )
