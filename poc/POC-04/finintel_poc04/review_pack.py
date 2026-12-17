"""验证百段人工复核包，不将缺少 ASR 的样本当作可评分原稿。"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from finintel_poc04.audio import inspect_pcm_wav
from finintel_poc04.listening import (
    ROOT,
    ROUNDS,
    Clip,
    digest,
    evaluate,
    load_clips,
    read_labels,
)
from finintel_poc04.models import AsrResult


@dataclass(frozen=True)
class PendingAudio:
    key: str
    path: str


def extra_clips(pending: list[PendingAudio], rows: list[dict[str, Any]]) -> list[Clip]:
    log = ROOT / "extra40/poc04-extra40-20261217-01/log.jsonl"
    if not log.exists():
        return []
    lines = log.read_text().splitlines()
    if len(lines) != 80:
        raise ValueError("补充 ASR 未完成，先对账")
    clips = []
    for item, row, line in zip(pending, rows, lines[1::2], strict=True):
        event = json.loads(line)
        result = AsrResult.model_validate(event["result"])
        if (
            item.key != event["key"]
            or result.source_sha256 != row["sha256"]
            or not result.text.strip()
            or result.duration_ms != 30000
        ):
            raise ValueError("补充 ASR 回执与音频不匹配")
        clips.append(Clip(item.key, item.path, result))
    return clips


def check_pack() -> dict[str, Any]:
    baseline = load_clips(ROOT)
    base = ROOT / "blind-v1"
    if evaluate(baseline, {}, {}, {})["dataset_sha256"] != (base / "dataset.sha256").read_text():
        raise ValueError("原盲听集版本不匹配")
    extra = ROOT / "extra40"
    rows = json.loads((extra / "manifest.json").read_text())
    pending = []
    hashes = {c.result.source_sha256 for c in baseline}
    sources = json.loads((ROOT / "real-03/manifest.json").read_text())
    used = {(r["source"], r["start_sample"]) for r in sources["audio"]}
    limits = {r["id"]: r["samples"] for r in sources["sources"]}
    for row in rows:
        key = row["key"]
        if not re.fullmatch("C[123]-[0-9]{3}", key):
            raise ValueError("扩展音频编号不合法")
        src, start = int(key[1]), int(key[3:]) * 480000
        path = extra / "audio" / f"{key}.wav"
        info = inspect_pcm_wav(path)
        if (
            row["source"] != src
            or row["start_sample"] != start
            or row["samples"] != 480000
            or start + 480000 > limits[src]
            or (src, start) in used
            or info.sha256 != row["sha256"]
            or info.sha256 in hashes
            or info.duration_ms != 30000
            or info.channels != 1
            or info.sample_rate != 16000
            or info.sample_width_bytes != 2
        ):
            raise ValueError("扩展集音频重复、版本或边界不匹配")
        hashes.add(info.sha256)
        used.add((src, start))
        pending.append(PendingAudio(key, str(path.relative_to(ROOT))))
    if len(pending) != 40 or len(hashes) != 100:
        raise ValueError("音频集合不完整")
    a, b, c = [read_labels((base / f"{r}.md").read_text(), baseline, r) for r in ROUNDS]
    score = evaluate(baseline, a, b, c)
    x, y, z = [read_labels((extra / f"{r}.md").read_text(), pending, r) for r in ROUNDS]
    disputes = {k for k in x.keys() & y.keys() if x[k] != y[k]}
    more = extra_clips(pending, rows)
    combined = baseline + more
    if len({c.result.request_id for c in combined}) != len(combined):
        raise ValueError("ASR 请求编号重复")
    all_scores = evaluate(combined, a | x, b | y, c | z) if more else None
    return dict(
        combined=all_scores,
        audio_count=len(hashes),
        audio_minutes=len(hashes) // 2,
        audio_set_sha256=digest(json.dumps(sorted(hashes))),
        extra_manifest_sha256=hashlib.sha256((extra / "manifest.json").read_bytes()).hexdigest(),
        asr_originals=len(combined),
        pending_asr=len(pending) - len(more),
        first=len(a) + len(x),
        second=len(b) + len(y),
        baseline_status=score["status"],
        extra_disputes=sorted(disputes - z.keys()),
        extra_resolved=len(x.keys() & y.keys()) - len(disputes - z.keys()),
    )


if __name__ == "__main__":
    print(json.dumps(check_pack(), indent=2))
