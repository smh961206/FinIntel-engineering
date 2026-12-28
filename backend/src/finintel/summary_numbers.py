"""PT-010 模型修复、分章补引和发布阅读共用的数字依据。"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

# 比较原文中的完整数值和单位，避免把 15% 的尾数当成 5%。
NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)*(?:月\d+日?|%|％|亿元|万元|元|亿|万|年|日|点)?")
INDEX_NAME = re.compile(r"(?:沪深|中证|上证|深证|科创|创业板|北证)\s*\d{2,4}")


def numbers(text: str) -> set[str]:
    # 沪深300、中证1000等是指数名称的一部分，不是金额、日期或涨跌数值。
    normalized = INDEX_NAME.sub("", text.replace("％", "%"))
    return set(NUMBER.findall(normalized))


def unsupported_fields(report: Mapping[str, Any], sources: Mapping[str, set[str]]) -> list[str]:
    """只返回无依据字段的位置。调用方先核实结构、引用的有效性和采用稿归属。"""
    errors: list[str] = []

    def check(path: str, value: str, refs: Iterable[str]) -> None:
        if numbers(value) - set().union(*(sources[ref] for ref in refs)):
            errors.append(path)

    cited: set[str] = set()
    for i, section in enumerate(report["sections"]):
        refs = section["anchor_refs"]
        cited.update(refs)
        for field in ("heading", "text"):
            check(f"sections.{i}.{field}", section[field], refs)
    check("brief", report["brief"], report["brief_anchor_refs"])
    check("title", report["title"], cited)
    return errors
