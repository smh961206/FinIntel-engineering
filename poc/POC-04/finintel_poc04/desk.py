"""方案 C 本地工作区。只读原始材料，辅助结果永不并入盲听评测。"""

import html
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from finintel_poc04.chart_review import WIDTHS, parse
from finintel_poc04.listening import (
    ROOT,
    Clip,
    Label,
    contains,
    digest,
    evaluate,
    load_clips,
    normalize,
)
from finintel_poc04.local_audit import audit, numbers
from finintel_poc04.review_pack import PendingAudio, check_pack, extra_clips

type Group = Literal["assist", "blind", "chart"]
GROUPS: tuple[Group, ...] = ("assist", "blind", "chart")
FIELDS = {
    "A1": "高点 上方低点 下方低点",
    "A2": "第一处 第二处 第三处 第四处 第五处",
    "B1": "MA5 DIF M",
    "B2": "高点 低点 最新指数",
    "B3": "紫色虚线",
    "B4": "2021A 2022E",
    "B5": "2025年1–9月 2024年",
    "B6": "证券代码 半年营收 2021E营收",
    "B7": "证券代码 目标价 当前价",
    "B8": "公用事业 计算机 电子",
    "B9": "超大单 大单 主力合计",
    "B10": "支撑数字",
}


@dataclass(frozen=True)
class Item:
    key: str
    path: Path
    prompt: str
    hint: str
    clip: Clip | None = None
    readings: tuple[str, ...] = ()


def materials() -> dict[Group, list[Item]]:
    pack = check_pack()
    if pack["asr_originals"] != 100:
        raise ValueError("原始音频包缺失")
    audit()
    rows = json.loads((ROOT / "extra40/manifest.json").read_text())
    more = extra_clips(
        [PendingAudio(r["key"], "extra40/audio/" + r["key"] + ".wav") for r in rows], rows
    )

    def audio(c: Clip) -> Item:
        return Item(c.key, ROOT / c.path, "", c.result.text, c)

    groups: dict[Group, list[Item]] = {
        "assist": list(map(audio, more)),
        "blind": list(map(audio, load_clips(ROOT))),
        "chart": [],
    }
    _, questions = parse((ROOT / "charts/第一轮.md").read_text())
    for i, letter in enumerate("AB", 1):
        folder = ROOT / f"real-{i:02}"
        lines = (folder / f"poc04-real-20261217-{i:02}/log.jsonl").read_text().splitlines()
        results = {e["key"]: e["result"] for e in map(json.loads, lines) if "result" in e}
        for n in range(1, 3 if i == 1 else 11):
            key = f"{letter}{n}"
            image = folder / (f"safe-{n}.png" if i == 1 else f"inputs/{n:02}.png")
            vision = results[f"vision-{n}"]["text"]
            pages = results[f"ocr-{n}"]["pages"]
            text = "\n".join(p["text"] for p in pages)
            state = "截断" if any(p["finish_reason"] != "stop" for p in pages) else "原文"
            hint = f"Vision\n{vision}\n\nOCR · {state}\n{text or '空白'}"
            groups["chart"].append(Item(key, image, questions[key], hint, readings=(text, vision)))
    return groups


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    values: list[str] = Field(max_length=10)
    note: str = Field(default="", max_length=500)
    status: Literal["draft", "later", "done"]


class Save(Entry):
    group: Group
    phase: int = Field(ge=0, le=2)
    key: str
    rev: int


def label(values: list[str]) -> Label:
    text, terms = values
    entities = (
        frozenset() if terms == "无" else frozenset(normalize(t.strip()) for t in terms.split("、"))
    )
    if not normalize(text) or any(not t or not contains(normalize(text), t) for t in entities):
        raise ValueError("请填写原文和其中的实体，用顿号分隔。没有实体请填“无”。")
    return Label(text.strip(), entities)


def clean(entry: Entry, width: int) -> Entry:
    if len(entry.values) != (2 * width if width else 2) or any(len(s) > 5000 for s in entry.values):
        raise ValueError("字段数量或长度异常")
    if entry.status != "done":
        return entry
    entry.values = [v.strip() for v in entry.values]
    if any(not s or s == "不确定" for s in entry.values):
        raise ValueError("请补全每个字段，无法确定时请点“稍后复核”。")
    if width:
        for i in range(0, 2 * width, 2):
            num = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", entry.values[i].replace("−", "-"))
            if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", num):
                raise ValueError("读数只填数字，保留正负号、小数位和前导零。")
            entry.values[i] = num
    else:
        label(entry.values)
    return entry


def atomic(path: Path, data: str) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


class Desk:
    def __init__(self, groups: dict[Group, list[Item]], folder: Path):
        self.groups = groups
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = folder / "state.json"
        self.version = digest(
            json.dumps(
                [
                    (
                        g,
                        i.key,
                        i.prompt,
                        digest(i.hint),
                        i.clip.result.source_sha256 if i.clip else None,
                    )
                    for g in GROUPS
                    for i in groups[g]
                ]
            )
        )
        self.rev = 0
        self.entries: dict[str, Entry] = {}
        if self.path.exists():
            state = json.loads(self.path.read_text())
            if state["dataset"] != self.version:
                raise ValueError("样本已更改，保留旧进度并停止")
            self.entries = {k: Entry.model_validate(v) for k, v in state["entries"].items()}
            self.rev = state["rev"]

    def get(self, group: Group, phase: int, item: Item) -> Entry:
        return self.entries.get(f"{group}/{phase}/{item.key}", Entry(values=[], status="draft"))

    def pending(self, g: Group) -> list[Item]:
        return [i for i in self.groups[g] if self.get(g, 0, i).values != self.get(g, 1, i).values]

    def phase(self, g: Group) -> int:
        for p in range(2):
            if any(self.get(g, p, i).status != "done" for i in self.groups[g]):
                return p
        return 2

    def items(self, g: Group) -> list[Item]:
        p = self.phase(g)
        items = self.pending(g) if p == 2 else self.groups[g]
        return sorted(items, key=lambda i: digest(str(p) + i.key))

    def summary(self) -> dict[str, Any]:
        info = {}
        for g in GROUPS:
            p = self.phase(g)
            rows = self.items(g)
            info[g] = dict(
                phase=p,
                total=len(self.groups[g]),
                rows=[
                    dict(
                        key=i.key,
                        status=self.get(g, p, i).status
                        if f"{g}/{p}/{i.key}" in self.entries
                        else "todo",
                    )
                    for i in rows
                ],
            )
        return dict(rev=self.rev, groups=info)

    def find(self, g: Group, key: str) -> Item:
        for i in self.items(g):
            if i.key == key:
                return i
        raise ValueError("当前轮次没有该条目，请刷新")

    def detail(self, g: Group, key: str) -> dict[str, Any]:
        i = self.find(g, key)
        p = self.phase(g)
        e = self.get(g, p, i)
        width = WIDTHS[key] if g == "chart" else 0
        hint = i.hint if g == "assist" or p == 2 else ""
        values = e.values or ([""] * (width * 2) if width else [hint if g == "assist" else "", ""])
        return dict(
            rev=self.rev,
            phase=p,
            prompt=i.prompt,
            values=values,
            note=e.note,
            fields=FIELDS[key].split() if width else [],
            hint=hint,
            previous=[self.get(g, r, i).values for r in range(2)] if p == 2 else [],
        )

    def save(self, req: Save) -> None:
        g, p = req.group, req.phase
        if req.rev != self.rev or p != self.phase(g):
            raise ValueError("进度已更新，请复制当前输入后刷新页面。")
        item = self.find(g, req.key)
        entry = clean(
            Entry(values=req.values, note=req.note, status=req.status),
            WIDTHS[item.key] if g == "chart" else 0,
        )
        updated = {**self.entries, f"{g}/{p}/{item.key}": entry}
        data = dict(
            dataset=self.version,
            rev=self.rev + 1,
            entries={k: v.model_dump() for k, v in updated.items()},
        )
        atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2))
        self.entries = updated
        self.rev += 1

    def score(self) -> dict[str, Any]:
        clips = [i.clip for i in self.groups["blind"] if i.clip]
        labels = [
            {
                i.key: label(e.values)
                for i in self.groups["blind"]
                if (e := self.get("blind", p, i)).status == "done"
            }
            for p in range(3)
        ]
        return evaluate(clips, *labels)

    def resolved(self, g: Group) -> list[tuple[Item, Entry]]:
        if self.phase(g) != 2:
            return []
        conflicts = {i.key for i in self.pending(g)}
        chosen = [(i, self.get(g, 2 if i.key in conflicts else 0, i)) for i in self.groups[g]]
        return [(i, e) for i, e in chosen if e.status == "done"]

    def chart_metrics(self) -> dict[str, int]:
        results = self.resolved("chart")
        counts = {"fields": 0, "OCR": 0, "Vision": 0}
        for item, e in results:
            counts["fields"] += len(e.values) // 2
            for kind, source in zip(("OCR", "Vision"), item.readings, strict=True):
                found = numbers(source)
                counts[kind] += sum(v.removeprefix("+") in found for v in e.values[::2])
        return counts

    def export(self) -> str:
        report = ["# POC-04 人工复核记录", "", "仅独立盲听组参与 ASR 基线评分。辅助结果单独保存。"]
        score = self.score()
        if score["status"] == "scored":
            report.append(f"独立盲听 CER 为 {float(str(score['cer'])):.2%}。")
        metrics = self.chart_metrics()
        if metrics["fields"]:
            report.append(
                f"已复核 {metrics['fields']} 个读数，OCR 命中 {metrics['OCR']} 个，"
                f"Vision 命中 {metrics['Vision']} 个。仅核对数值出现，不代表列名或单位正确。"
            )
        for g, title in zip(GROUPS, ["AI 辅助", "独立盲听", "图表"], strict=True):
            rows = self.resolved(g)
            report.extend(["", f"## {title} · 已定稿 {len(rows)}/{len(self.groups[g])}", ""])
            for i, e in rows:
                content = " · ".join(e.values)
                if g == "chart":
                    content = "、".join(
                        f"{name} {v} {unit}"
                        for name, v, unit in zip(
                            FIELDS[i.key].split(), e.values[::2], e.values[1::2], strict=True
                        )
                    )
                report.append(f"### {i.key}")
                report.append("<pre>" + html.escape(content) + "</pre>")
        return "\n".join(report) + "\n"
