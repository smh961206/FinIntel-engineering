"""POC-04 三批真实 ASR 回执的本地双轮盲听与基线评测。"""

import argparse
import hashlib
import json
import math
import re
import statistics
import unicodedata
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from finintel_poc04.audio import inspect_pcm_wav
from finintel_poc04.models import AsrResult

ROOT = Path(__file__).resolve().parents[3] / "data/poc04"
ROUNDS = ("第一轮", "第二轮", "仲裁")


@dataclass(frozen=True)
class Clip:
    key: str
    path: str
    result: AsrResult


@dataclass(frozen=True)
class Label:
    text: str
    entities: frozenset[str]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def load_clips(root: Path) -> list[Clip]:
    clips: list[Clip] = []
    for batch, count in enumerate((19, 29, 12), 1):
        folder = root / f"real-{batch:02}"
        samples = json.loads((folder / "manifest.json").read_text())["audio"]
        log = folder / f"poc04-real-20261217-{batch:02}" / "log.jsonl"
        records: dict[str, AsrResult] = {}
        for line in log.read_text().splitlines():
            event = json.loads(line)
            if "source_sha256" in event.get("result", {}):
                key = event["key"]
                if key in records:
                    raise ValueError("重复 ASR 回执")
                records[key] = AsrResult.model_validate(event["result"])
        full = [x for x in samples if x["samples"] == 480000]
        if len(full) != count:
            raise ValueError("整片数量与批次不符")
        for item in full:
            path = folder / item["file"]
            if not re.fullmatch(
                r"(?:inputs/)?[a-z0-9-]+\.wav", item["file"]
            ) or not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError("音频路径越界")
            result = records.pop(path.stem)
            info = inspect_pcm_wav(path)
            with wave.open(str(path), "rb") as stream:
                pcm = stream.readframes(480001)
            if not (
                item["sha256"] == info.sha256 == result.source_sha256
                and info.sample_rate == 16000
                and info.channels == 1
                and len(pcm) == 960000
                and info.duration_ms == result.duration_ms == 30000
                and result.text.strip()
            ):
                raise ValueError("原始回执、清单或整片不一致")
            clips.append(Clip(f"B{batch}-{path.stem}", str(path.relative_to(root)), result))
    if (
        len({c.result.source_sha256 for c in clips}) != 60
        or len({c.result.request_id for c in clips}) != 60
    ):
        raise ValueError("音频或请求重复")
    return clips


def normalize(text: str) -> str:
    # 不将汉字数词与阿拉伯数字互换，保留正负号、百分号和小数点。
    text = unicodedata.normalize("NFKC", text).lower().replace("−", "-")
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", "", text)
    return re.sub(r"""[\s,。!?、:;“”"'‘’()【】《》…]""", "", text)


def distance(ref: str, hyp: str) -> int:
    previous = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        row = [i]
        for j, b in enumerate(hyp, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = row
    return previous[-1]


class AudioLink(Protocol):
    @property
    def key(self) -> str: ...
    @property
    def path(self) -> str: ...


def form(clips: Sequence[AudioLink], name: str) -> str:
    lines = [
        f"# POC-04 · {name}",
        "",
        "点击片段编号播放。每行只填最后两格。听不清先留空，勿参照机器稿。",
        "逐字记录口误及重复。金融实体按原文填写，用顿号分隔，无实体填“无”。",
        "两轮独立完成。分歧请重新听取音频后填写仲裁表对应行。",
        "",
        "|片段|人工听写|金融实体|",
        "|---|---|---|",
    ]
    for c in sorted(clips, key=lambda c: digest(name + c.key)):
        lines.append(f"|[{c.key}](../{c.path})| | |")
    return "\n".join(lines) + "\n"


def read_labels(content: str, clips: Sequence[AudioLink], name: str) -> dict[str, Label]:
    template = form(clips, name).splitlines()
    lines = content.splitlines()
    if len(lines) != len(template) or lines[: -len(clips)] != template[: -len(clips)]:
        raise ValueError(f"{name}模板或行数不符")
    labels = {}
    for line, base in zip(lines[-len(clips) :], template[-len(clips) :], strict=True):
        parts = line.split("|")
        if len(parts) != 5 or parts[0] or parts[-1] or parts[1] != base.split("|")[1]:
            raise ValueError(f"{name}片段顺序或链接不符")
        key = parts[1].split("]")[0][1:]
        text, terms = parts[2].strip(), parts[3].strip()
        if not text or not terms:
            continue
        entities = (
            frozenset(normalize(t) for t in terms.split("、")) if terms != "无" else frozenset()
        )
        if not normalize(text) or any(not t or not contains(normalize(text), t) for t in entities):
            raise ValueError(f"{name} {key} 参考稿无效或实体未出现在稿中")
        labels[key] = Label(text, entities)
    return labels


def contains(text: str, term: str) -> bool:
    left = r"(?<![0-9a-z])" if re.match("[0-9a-z]", term) else ""
    right = r"(?![0-9a-z])" if re.search("[0-9a-z]$", term) else ""
    return re.search(left + re.escape(term) + right, text) is not None


def evaluate(
    clips: list[Clip],
    first: dict[str, Label],
    second: dict[str, Label],
    decisions: dict[str, Label],
) -> dict[str, object]:
    missing = []
    conflicts = []
    resolved = []
    errors = chars = hits = total = 0
    for c in clips:
        k = c.key
        if k not in first or k not in second:
            missing.append(k)
            continue
        label = first[k]
        if label != second[k]:
            if k not in decisions:
                conflicts.append(k)
                continue
            label = decisions[k]
            resolved.append(k)
        ref = normalize(label.text)
        hyp = normalize(c.result.text)
        chars += len(ref)
        errors += distance(ref, hyp)
        total += len(label.entities)
        hits += sum(contains(hyp, t) for t in label.entities)
    ready = bool(chars) and not missing and not conflicts
    times = sorted(c.result.elapsed_ms for c in clips)
    return dict(
        version="asr-blind-v1",
        clips=len(clips),
        first=len(first),
        second=len(second),
        dataset_sha256=digest(
            json.dumps([(c.key, c.result.source_sha256, digest(c.result.text)) for c in clips])
        ),
        median_ms=statistics.median(times),
        p95_ms=times[math.ceil(0.95 * len(times)) - 1],
        missing=missing,
        conflicts=conflicts,
        adjudicated=resolved,
        status="scored" if ready else "pending_review",
        reference_chars=chars if ready else None,
        edits=errors if ready else None,
        cer=errors / chars if ready else None,
        entity_count=total if ready else None,
        entity_hits=hits if ready else None,
        entity_recall=hits / total if ready and total else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "score"])
    args = parser.parse_args()
    clips = load_clips(ROOT)
    output = ROOT / "blind-v1"
    fingerprint = str(evaluate(clips, {}, {}, {})["dataset_sha256"])
    if args.action == "init":
        output.mkdir(mode=0o700)
        (output / "dataset.sha256").write_text(fingerprint)
        for name in ROUNDS:
            (output / f"{name}.md").write_text(form(clips, name))
    if (output / "dataset.sha256").read_text() != fingerprint:
        raise ValueError("音频或原稿版本变化，禁止沿用旧标注")
    contents = [(output / f"{name}.md").read_text() for name in ROUNDS]
    labels = [read_labels(s, clips, n) for s, n in zip(contents, ROUNDS, strict=True)]
    report = evaluate(clips, labels[0], labels[1], labels[2])
    report["form_hashes"] = [digest(s) for s in contents]
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
