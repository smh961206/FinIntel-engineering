"""直播时间轴写入前的主题标题收敛。原始模型结果不改写。"""

from __future__ import annotations

import re
from typing import Any

MAX_TIMELINE_HEADING_CHARS = 15
_CLAUSE = re.compile(r"[；;，,。！？|｜]|…+|\.{3,}")
_OPENING_TO_CLOSING = {"（": "）", "(": ")", "【": "】", "[": "]", "《": "》"}


def _without_unclosed_suffix(text: str) -> str:
    """截断后去掉从半个括号开始的后缀，保留完整主题名。"""
    stack: list[tuple[int, str]] = []
    for index, char in enumerate(text):
        if char in _OPENING_TO_CLOSING:
            stack.append((index, _OPENING_TO_CLOSING[char]))
        elif stack and char == stack[-1][1]:
            stack.pop()
    if not stack:
        return text
    prefix = text[: stack[0][0]].rstrip(" ：:、，,；;-")
    return prefix or text[: stack[0][0]].strip()


def concise_timeline_heading(heading: str) -> str:
    """提取主题名作为持久化标题，论据和变化留给摘要。"""
    clean = " ".join(heading.split())
    if not clean:
        return ""
    colon = min((index for mark in ("：", ":") if (index := clean.find(mark)) > 0), default=-1)
    if colon > 0:
        prefix = _CLAUSE.split(_without_unclosed_suffix(clean[:colon].strip()), maxsplit=1)[
            0
        ].strip()
        if 2 <= len(prefix) <= MAX_TIMELINE_HEADING_CHARS:
            return prefix
    clause = _without_unclosed_suffix(_CLAUSE.split(clean, maxsplit=1)[0].strip())
    if not clause:
        return ""
    if len(clause) > MAX_TIMELINE_HEADING_CHARS:
        return _without_unclosed_suffix(clause[:MAX_TIMELINE_HEADING_CHARS]).strip()
    return clause


def concise_timeline_output(task_code: str, output: dict[str, Any]) -> dict[str, Any]:
    """复制并收敛 PT-003/PT-004 的标题，保留模型原始输出及所有其他字段。"""
    if task_code == "PT-004":
        return {
            **output,
            "entries": [
                {**entry, "heading": concise_timeline_heading(entry["heading"])}
                for entry in output["entries"]
            ],
        }
    if task_code == "PT-003":
        operations = []
        for operation in output["operations"]:
            if operation.get("op") == "APPEND" and isinstance(operation.get("entry"), dict):
                operation = {
                    **operation,
                    "entry": {
                        **operation["entry"],
                        "heading": concise_timeline_heading(operation["entry"]["heading"]),
                    },
                }
            operations.append(operation)
        return {**output, "operations": operations}
    return output
