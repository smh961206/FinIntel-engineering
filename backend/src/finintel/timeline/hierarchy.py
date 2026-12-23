"""PT-010 分层输入。按媒体顺序分组，只把已通过回查的摘要和对应原文送入上层。"""

from dataclasses import dataclass
from typing import Any

from .coverage import Coverage, Line
from .transcript_final import summary_payload, transcript_page_payload, windows

type Output = dict[str, Any]
FAN_IN = 4


@dataclass(frozen=True)
class SummaryNode:
    lines: tuple[Line, ...]
    payload: Output
    root: bool


def node_count(pages: int) -> int:
    if pages < 1:
        raise ValueError("无可用窗口")
    total = pages
    while pages > 1:
        pages = (pages + FAN_IN - 1) // FAN_IN
        total += pages
    return total


def next_node(
    coverage: Coverage, finals: tuple[Output, ...], saved: tuple[Output, ...]
) -> SummaryNode:
    pages = windows(coverage)
    size = len(pages)
    if size != len(finals) or len(saved) >= node_count(size):
        raise ValueError("分层检查点不完整")
    index = len(saved)
    if index < size:
        lines = pages[index]
        payload = summary_payload(coverage, (finals[index],), lines)
        root = size == 1
    else:
        lines, payload, root = _parent_node(coverage, size, index, saved)
    payload["content_meta"]["scope"] = "整场" if root else "局部，禁止推断整场"
    return SummaryNode(lines, payload, root)


def _parent_node(
    coverage: Coverage, size: int, index: int, saved: tuple[Output, ...]
) -> tuple[tuple[Line, ...], Output, bool]:
    offset = 0
    while index >= offset + size + (size + FAN_IN - 1) // FAN_IN:
        offset += size
        size = (size + FAN_IN - 1) // FAN_IN
    start = offset + (index - offset - size) * FAN_IN
    children = saved[start : min(start + FAN_IN, offset + size)]
    entries = [
        {
            "heading": child["title"],
            "summary": child["brief"],
            "anchor_refs": child["brief_anchor_refs"],
            "state": "closed",
        }
        for child in children
    ]
    refs = {ref for entry in entries for ref in entry["anchor_refs"]}
    lines = tuple(line for line in coverage.lines if str(line.anchor_id) in refs)
    if len(lines) != len(refs) or not lines:
        raise ValueError("分层摘要缺少原文")
    payload = summary_payload(coverage, ({"entries": entries, "coverage_notes": []},), lines)
    return lines, payload, size <= FAN_IN


def next_transcript_node(coverage: Coverage, saved: tuple[Output, ...]) -> SummaryNode:
    """只依据冻结最终逐字稿生成总结树，不读取或等待 PT-004。"""

    pages = windows(coverage)
    size = len(pages)
    if len(saved) >= node_count(size):
        raise ValueError("最终逐字稿分层检查点已完整")
    index = len(saved)
    if index < size:
        lines = pages[index]
        payload = transcript_page_payload(coverage, lines)
        root = size == 1
    else:
        lines, payload, root = _parent_node(coverage, size, index, saved)
    payload["content_meta"]["scope"] = "整场" if root else "局部，禁止推断整场"
    return SummaryNode(lines, payload, root)
