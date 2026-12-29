"""PT-010 模型修复、分章补引和发布阅读共用的数字依据。"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

# 仅折叠数值内部的排版差异。换行可能是本地摘录中两条不同的原文。
_SPACE = r"[ \t\u00a0\u3000]*"
_UNIT = (
    r"[%％]|个百分点|个?基点|年|日|号|点|倍|月"
    rf"|(?:万{_SPACE}亿|亿|万)(?:{_SPACE}(?:美元|港元|元|股))?|美元|港元|元|股"
)
# 带日期的月份优先匹配。避免将“12月15%”里的涨幅吞成日期。
_DAY = rf"\d{{1,2}}(?:{_SPACE}[日号]|(?!\d|[.．,]\d|{_SPACE}(?:{_UNIT})))"
# 只豁免完整的常见指数名。不能删除“上证3500点”的点位或截掉长数字的前缀。
_INDEX = (
    rf"(?:沪深{_SPACE}300|中证{_SPACE}(?:1000|2000|500|800|100)"
    rf"|上证{_SPACE}(?:50|180|380)|深证{_SPACE}100|(?:科创|创业板|北证){_SPACE}50)"
    # “沪深300日线”是指数与图表周期相连，不能提取为“300日”。
    # 只有完整指数名紧邻周期词时适用，仍核对“300日均线”等显式数值。
    rf"(?:(?={_SPACE}[日月年]线)|(?!\d|[.．,]\d|{_SPACE}(?:{_UNIT})))"
)
_VALUE = (
    rf"(?:[+\-＋－−]{_SPACE})?\d+(?:[.．,]\d+)*"
    rf"(?:{_SPACE}(?:月{_SPACE}{_DAY}|{_UNIT}))?"
)
TOKEN = re.compile(rf"(?P<index>{_INDEX})|(?P<value>{_VALUE})")
_FORMAT = str.maketrans("．％＋－−０１２３４５６７８９", ".%+--0123456789", " \t\u00a0\u3000")


def numbers(text: str) -> set[str]:
    return {
        token["value"].translate(_FORMAT)
        for token in TOKEN.finditer(text)
        if token.lastgroup == "value"
    }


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
