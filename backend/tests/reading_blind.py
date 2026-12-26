"""PT-026 本机离线盲标。只接收已获授权的只读快照，不连接数据库或供应商。"""

import argparse
import json
import os
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from finintel.ai.errors import AIError
from finintel.ai.models import PromptEnvelope
from finintel.ai.prompt_review import validate_domain
from finintel.ai.resources import canonical_sha256
from finintel.ai.strict_json import parse_strict_json, strict_dumps
from finintel.transcription.reading_layout import (
    WINDOW_SIZE,
    BoundarySelection,
    Candidate,
    SourceLine,
    candidates,
    compile_selection,
    document_id,
    input_digest,
    needs_semantic_selection,
    target_lines,
    window_boundaries,
)
from finintel.transcription.reading_layout_jobs import Window, build_reading_envelope

TEMPLATE = Path(__file__).resolve().parents[2] / "evals/ai/pt-026-label.html"
MARKER = "__FININTEL_WINDOWS__"


class FrozenInput(BaseModel):
    """保留真实序号、时间范围、原稿与校对版本。标注页只暴露输入正文及合法候选。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    session_id: UUID
    source_run_id: UUID
    as_of: AwareDatetime
    spec: Window
    envelope_hash: str
    segments: tuple[SourceLine, ...]

    @property
    def key(self) -> str:
        return canonical_sha256(self.model_dump(mode="json"))[:20]

    @property
    def versions(self) -> list[str]:
        return list(dict.fromkeys(str(line.version_id) for line in self.segments))

    def rebuild(self) -> tuple[tuple[SourceLine, ...], tuple[Candidate, ...], PromptEnvelope]:
        spec, lines = self.spec, self.segments
        left = spec.window * WINDOW_SIZE
        seqs = [s.sequence_no for s in lines]
        if (
            not spec.pilot_hash
            or spec.fake_output is not None
            or not lines
            or seqs != sorted(set(seqs))
            or len({s.id for s in lines}) != len(lines)
            or seqs[0] < max(0, left - 1)
            or seqs[-1] > left + WINDOW_SIZE
            or any(s.part_no != spec.part_no or not 0 <= s.start_ms < s.end_ms for s in lines)
            or input_digest(lines) != spec.digest
        ):
            raise ValueError("窗口范围、来源或输入版本摘要不符")
        # 历史请求摘要只能核实实际送模的部分。排除窗外、重复或没有时间空档的伪边界。
        declared = frozenset((spec.part_no, seq) for seq in spec.audio_gap_after)
        if window_boundaries(lines, declared) != spec.audio_gap_after:
            raise ValueError("历史窗口的音频缺口与相邻分片不符")
        options = candidates(lines, spec.window, spec.audio_gap_after)
        if not needs_semantic_selection(options):
            raise ValueError("没有可供语义评测的断点")
        envelope = build_reading_envelope(lines, options, spec).model_copy(
            update={"as_of": self.as_of}
        )
        if canonical_sha256(envelope.model_dump(mode="json")) != self.envelope_hash:
            raise ValueError("未能精确重建历史入模请求")
        return lines, options, envelope

    def label(self, output: BoundarySelection) -> dict[str, Any]:
        _, options, envelope = self.rebuild()
        validate_domain("PT-026", envelope, output.model_dump())
        compile_selection(options, output)
        return {
            "id": self.key,
            "task": "PT-026",
            "quality": "本地盲标，独立复核状态另记",
            "expected": "valid",
            "context": self.model_dump(mode="json"),
            "sample_version_ids": self.versions,
            "output": output.model_dump(),
        }


def audit(row: dict[str, Any]) -> tuple[FrozenInput, BoundarySelection]:
    """只接受当前模型版本的完整注释。按来源顺序反向还原，编译回去须逐分片相等。"""
    entry = row["entry"]
    item = FrozenInput.model_validate(
        {
            **{
                k: entry[k]
                for k in ("session_id", "source_run_id", "as_of", "spec", "envelope_hash")
            },
            "segments": row["lines"],
        }
    )
    spec = item.spec
    if (
        entry["doc_id"] != str(document_id(spec.content_id, spec.part_no, spec.window))
        or entry["layout_digest"] != spec.digest
        or entry["sample_version_ids"] != item.versions
        or sorted(entry["version_inputs"]) != sorted(item.versions)
        or entry["prompts"] != [str(v) for v in spec.prompt_version_ids]
    ):
        raise ValueError("历史分段文档、运行快照与实际输入不匹配")
    _, options, envelope = item.rebuild()
    annotations = entry["annotations"]

    def refs(field: str) -> list[str]:
        return [
            f"s{line.sequence_no}:{offset}"
            for line in item.segments
            for offset in annotations.get(str(line.id), {}).get(field, [])
        ]

    selected = BoundarySelection(
        sentence_end_refs=refs("sentence_ends"), paragraph_end_refs=refs("paragraph_ends")
    )
    validate_domain("PT-026", envelope, selected.model_dump())
    if strict_dumps(compile_selection(options, selected)) != strict_dumps(annotations):
        raise ValueError("断点还原后与历史分片标注不同")
    return item, selected


def blind_page(items: list[FrozenInput]) -> str:
    windows = []
    for item in items:
        _, _, envelope = item.rebuild()
        windows.append(
            {
                "id": item.key,
                "segments": envelope.payload["segments"],
                "candidates": envelope.payload["candidates"],
            }
        )
    template = TEMPLATE.read_text(encoding="utf-8")
    if not windows or template.count(MARKER) != 1:
        raise ValueError("缺少盲标数据或模板占位符")
    return template.replace(MARKER, strict_dumps(windows).replace("<", "\\u003c"))


def review_set(path: Path) -> tuple[list[FrozenInput], dict[str, BoundarySelection]]:
    items: list[FrozenInput] = []
    history = {}
    seen = set()
    for n, raw in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        if not raw.strip():
            continue
        try:
            item, output = audit(parse_strict_json(raw))
        except (KeyError, TypeError, ValueError, AttributeError, AIError):
            # 不将包含原文的反序列化异常写入终端或报告。
            raise ValueError(f"第 {n} 行无法还原，停止使用该批次") from None
        k = (item.spec.part_no, item.spec.window)
        if k in seen or any(
            other.session_id != item.session_id
            or other.spec.content_id != item.spec.content_id
            or other.source_run_id == item.source_run_id
            for other in items
        ):
            raise ValueError("盲标批次含重复运行、重复窗口或多个场次")
        items.append(item)
        history[item.key] = output
        seen.add(k)
    if not items:
        raise ValueError("空批次")
    return items, history


def summary(items: list[FrozenInput]) -> str:
    """盲标前仅披露输入规模和结构检查，隐藏模型的选择。"""
    lines = [s for item in items for s in target_lines(item.segments, item.spec.window)]
    points = [p for item in items for p in item.rebuild()[2].payload["candidates"]]
    required = sum(p["required"] for p in points)
    prompts = len({item.spec.prompt_version_ids for item in items})
    return f"""# PT-026 历史分段核验

场次 `{str(items[0].session_id)[:8]}`。本机离线复核，不发送模型请求。

| 检查项 | 结果 |
|---|---:|
| 去重后的语义窗口 | {len(items)} |
| 原稿、校对版本、邻文及历史请求摘要一致 | {len(items)} |
| 断点经现行校验并可编译回历史注释 | {len(items)} |
| 历史提示词版本组合 | {prompts} |
| 目标分片（不重复计算邻文） | {len(lines)} |
| 有正文的目标分片 | {sum(bool(s.text.strip()) for s in lines)} |
| 目标正文字符 | {sum(len(s.text) for s in lines)} |
| 人工判断点 | {len(points) - required} |
| 强制段末（只作硬校验） | {required} |

以上只核验导入的成功运行。不能据此推断全场成功率、句意完整性或模型优劣。

## 下一步

1. 打开[本地盲标页](blind.html)。在提交标注前不要查看历史输出。
2. 在相邻分片之间连续阅读。判断每处应连读、结束一句还是结束一段。段末同时计为句末。
3. 完成标注后下载 JSON。刷新或关闭页面会清空尚未下载的选择。请保留独立复核记录。
4. 独立标注齐备后再计算历史误切、漏切和 F1。真实基线与候选对照仍需同一输入的两侧报告。
"""


def save(path: Path, body: str) -> None:
    with open(
        path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)
    ) as file:
        file.write(body)


class BlindLabels(BaseModel):
    """区分盲标导出与历史模型结果。复核人的独立性仍需人工确认。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    format: Literal["pt-026-blind.v1"]
    windows: dict[str, BoundarySelection]


def merge(items: list[FrozenInput], labels: Path) -> str:
    outputs = BlindLabels.model_validate(
        parse_strict_json(labels.read_text(encoding="utf-8"))
    ).windows
    if outputs.keys() != {item.key for item in items}:
        raise ValueError("请确认标注来自同一批次且没有漏标窗口")
    return "".join(strict_dumps(item.label(outputs[item.key])) + "\n" for item in items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="已核查来源的本地快照 JSONL")
    parser.add_argument("--labels", type=Path, help="仅导入盲标页下载的完整 JSON")
    args = parser.parse_args()
    samples, recorded = review_set(args.snapshot)
    folder = args.snapshot.parent
    if args.labels:
        try:
            complete = merge(samples, args.labels)
        except (KeyError, TypeError, ValueError, AIError):
            parser.error("标注无效，请检查来源、窗口完整性及断点")
        save(folder / args.labels.with_suffix(".jsonl").name, complete)
    else:
        save(folder / "blind.html", blind_page(samples))
        save(folder / "history.json", json.dumps({k: v.model_dump() for k, v in recorded.items()}))
        save(folder / "report.md", summary(samples))
    print(f"已核验 {len(samples)} 个窗口。未调用模型。")
