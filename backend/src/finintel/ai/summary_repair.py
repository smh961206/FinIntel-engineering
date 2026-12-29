"""自动综合沿用原有一次结构化修复。仅采纳能定位到原错误字段的修改。"""

import re
from dataclasses import dataclass
from typing import Any

from finintel.ai.errors import SemanticValidationError
from finintel.summary_focus import missing_focus
from finintel.summary_numbers import numbers

type Output = dict[str, Any]


@dataclass(frozen=True)
class NumberRepair:
    original: Output
    fields: tuple[str, ...]
    evidence: dict[str, set[str]]

    @classmethod
    def prepare(
        cls, original: Output, fields: tuple[str, ...], payload: Output
    ) -> "NumberRepair | None":
        if not fields:
            return None
        cited = {ref for s in original["sections"] for ref in s["anchor_refs"]}
        if payload.get("edition") == "概览" and missing_focus(
            payload, original["brief_anchor_refs"], cited
        ):
            # 首答还缺主线，冻结既有引用会让唯一一次修复无法纠正。
            return None
        sources = {r["ref"]: numbers(r["text"]) for r in payload["final_transcript"]}
        return cls(original, fields, sources)

    def _replace(self, before: str, after: str, refs: list[str]) -> str:
        """同一段有多句时，保护其他判断、条件和原始引用。"""
        old = re.split(r"(?<=[。！？])(?=.)", before)
        new = re.split(r"(?<=[。！？])(?=.)", after)
        if len(new) != len(old):
            raise SemanticValidationError("数字修复无法与原句一一对应")
        allowed = set().union(*(self.evidence[r] for r in refs))
        return "".join(b if numbers(a) - allowed else a for a, b in zip(old, new, strict=True))

    def apply(self, revised: Output) -> Output:
        original = self.original
        sections = [dict(s) for s in original["sections"]]
        output = {**original, "sections": sections}
        for path in self.fields:
            if path == "title":
                output["title"] = revised["title"]
            elif path == "brief":
                output["brief"] = self._replace(
                    original["brief"], revised["brief"], original["brief_anchor_refs"]
                )
            else:
                _, position, field = path.split(".")
                i = int(position)
                old = original["sections"][i]
                if i >= len(revised["sections"]):
                    raise SemanticValidationError("数字修复缺少原小节")
                new = revised["sections"][i]
                if (
                    new["heading"] != old["heading"] and f"sections.{i}.heading" not in self.fields
                ) or new["anchor_refs"] != old["anchor_refs"]:
                    raise SemanticValidationError("数字修复改变了原小节或引用")
                sections[i][field] = self._replace(old[field], new[field], old["anchor_refs"])
        return output
