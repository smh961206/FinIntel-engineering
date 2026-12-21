"""M1-03 对比同源录音的独立转写与已封存版本。文本差异不代表识别错误率。"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any


def clean(text: str) -> str:
    return "".join(x for x in text.casefold() if x.isalnum())


def percentile95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None


def onset(row: dict[str, Any], prefix: str) -> float | None:
    chars = ""
    starts = []
    for w in row["words"]:
        part = clean(w["word"])
        chars += part
        starts.extend([float(w["start"])] * len(part))
    key = clean(prefix)
    offset = chars.find(key)
    if not key or offset < 0 or chars.find(key, offset + 1) >= 0:
        return None
    result = row["start"] / 1000 + starts[offset]
    return result if row["start"] / 1000 <= result < row["end"] / 1000 else None


def read_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def sentence_matches(text: str, ends: list[int], local: str) -> list[str]:
    """只按相同文本锚点截取候选原文，绝不插值时间。"""
    positions = [i for i, ch in enumerate(local) if clean(ch)]
    matches = SequenceMatcher(
        None, clean(text), clean(local), autojunk=False
    ).get_matching_blocks()
    links = {a + i: b + i for a, b, size in matches for i in range(size)}
    result = []
    start = 0
    for end in sorted({*ends, len(text)}):
        if not start < end <= len(text):
            raise ValueError("句界不合法")
        left = len(clean(text[:start]))
        right = len(clean(text[:end]))
        indices = [links[i] for i in range(left, right) if i in links]
        candidate = "无可靠匹配"
        if indices and len(indices) * 2 >= right - left:
            candidate = local[positions[indices[0]] : positions[indices[-1]] + 1]
        result.append(f"- {text[start:end]} → {candidate}")
        start = end
    return result


def compare(folder: Path, reference: Path) -> str:
    cloud = read_lines(folder / "cloud.jsonl")
    versions = read_lines(reference / "input.jsonl")
    rows = [json.loads(p.read_text()) for p in sorted(folder.glob("1-*.json"))]
    if (
        not rows
        or len({r["seq"] for r in rows}) != len(rows)
        or len({r["model"] for r in rows}) != 1
    ):
        raise ValueError("样本为空、序号重复或模型版本不一致")
    repeated = Counter(clean(r["text"])[:18] for r in rows)
    pairs = []
    sims = []
    changed = []
    flagged = []
    full_text = ""
    ends: list[int] = []
    for r, c, v in zip(rows, cloud, versions, strict=True):
        seq = r["seq"]
        if (
            seq != c["seq"]
            or c["sha"] != v["sha"]
            or c["raw"] != v["raw"]
            or any(r[k] != v[k] for k in ("seq", "sha", "start", "end"))
        ):
            raise ValueError("音频或原始版本不匹配")
        local = clean(r["text"])
        sim = SequenceMatcher(None, clean(c["text"]), local, autojunk=False).ratio()
        sims.append(sim)
        if c["text"] != v["text"]:
            changed.append(seq)
        if (
            not local
            or (len(local) >= 18 and repeated[local[:18]] > 1)
            or re.search(r"(.{1,8})\1{5,}", local)
            or sim < 0.35
        ):
            flagged.append(seq)
        pairs += [
            f"## 分片 {seq}　{r['start'] / 1000:.3f}–{r['end'] / 1000:.3f} 秒",
            f"本地初稿（相似度 {sim:.1%}）　{r['text']}",
            f"云端原稿　{c['text']}",
        ]
        if seq in changed:
            pairs.append("云端校对稿　" + v["text"])
        ends.extend(len(full_text) + idx for idx in v["breaks"]["sentence_ends"])
        full_text += v["text"]
        for prefix, label in [("0", "去提示"), ("split", "去提示并拆分")]:
            retry = folder / f"{prefix}-{seq:03d}.json"
            if retry.exists():
                item = json.loads(retry.read_text())
                if any(
                    r[k] != item[k] for k in ("seq", "sha", "model", "start", "end")
                ):
                    raise ValueError("复测输入不匹配")
                pairs.append(
                    f"{label}复测（增益 {item['gain_db']:.2f} dB）　{item['text']}"
                )
    total = sum(r["seconds"] for r in rows)
    duration = sum(r["end"] - r["start"] for r in rows) / 1000
    report = [
        "# 本地 Whisper 与云端原稿对照",
        f"共 {len(rows)} 片，音频 {duration:.3f} 秒。首轮处理 {total:.2f} 秒，不含门禁、暂停与重启等待。实时率 {total / duration:.3f}，单片 P95 {percentile95([r['seconds'] for r in rows]):.2f} 秒。",
        f"进程 CPU 时间 {sum(r['cpu'] for r in rows):.2f} 秒，峰值 RSS {max(r['rss'] for r in rows) / 2**30:.2f} GiB，MLX 峰值 {max(r['mlx_peak'] for r in rows) / 2**30:.2f} GiB。两者不相加。",
        f"去标点后逐片平均相似度 {sum(sims) / len(sims):.1%}，不代表准确率。云端校对改变正文 {len(changed)} 片。",
        f"需复听 {flagged}（空稿、不同片前 18 字相同、短串连续重复至少 6 次或相似度低于 35%）。序号从 0 开始。",
    ]
    sentences = sentence_matches(full_text, ends, "".join(row["text"] for row in rows))
    pairs += ["## 跨分片逐句对照", "\n".join(sentences)]
    by_seq = {r["seq"]: r for r in rows}
    for file in ("allrefs", "hold"):
        errors = []
        details = []
        for line in (reference / file).read_text().splitlines():
            n, key, expected = line.split()
            start = onset(by_seq[int(n)], key)
            delta = None if start is None else abs(start - float(expected))
            if delta is not None:
                errors.append(delta)
            details.append(
                f"{n} {key}　{expected} 秒　"
                + (
                    "未唯一匹配"
                    if delta is None
                    else f"识别 {start:.3f} 秒，误差 {delta:.3f} 秒"
                )
            )
        p95 = percentile95(errors)
        summary = "无法计算" if p95 is None else f"{p95:.3f} 秒"
        report.append(
            f"{file} 独立词时间戳唯一匹配 {len(errors)}/{len(details)}，仅匹配项绝对误差 P95 {summary}。hold 是全集子集。"
        )
        if file == "allrefs":
            pairs += ["## 句首抽检", *details]
    report.append(
        "逐句按云端排版句界展示，箭头右边只摘录本地初稿中首尾相同字之间的候选文本。匹配不足一半时不摘录。差异及漏字请核对两份原稿和录音。"
    )
    return "\n\n".join(report + pairs) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    print(compare(args.folder, args.reference))
