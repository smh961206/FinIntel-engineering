"""直播时间轴写入前的主题标题收敛。原始模型结果不改写。"""

from __future__ import annotations

import re
from typing import Any

MAX_TIMELINE_HEADING_CHARS = 16
_CLAUSE = re.compile(r"[；;，,。！？|｜]")


def concise_timeline_heading(heading: str) -> str:
    """提取主题名作为持久化标题，论据和变化留给摘要。"""
    clean = " ".join(heading.split())
    if not clean:
        return ""
    colon = min((index for mark in ("：", ":") if (index := clean.find(mark)) > 0), default=-1)
    if colon > 0:
        prefix = clean[:colon].strip()
        if 2 <= len(prefix) <= MAX_TIMELINE_HEADING_CHARS:
            return prefix
    clause = _CLAUSE.split(clean, maxsplit=1)[0].strip() or clean
    if len(clause) > MAX_TIMELINE_HEADING_CHARS:
        return clause[: MAX_TIMELINE_HEADING_CHARS - 1] + "…"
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
