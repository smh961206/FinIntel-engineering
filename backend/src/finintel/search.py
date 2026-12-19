"""只读列表共用的字面文本搜索辅助。"""

from __future__ import annotations

from sqlalchemy import ColumnElement, Text, cast, func


def search_terms(query: str | None) -> tuple[str, ...]:
    """按空白拆分关键词；任务或场次编号的 # 前缀不参与匹配。"""
    if not query:
        return ()
    return tuple(
        term[1:] if term.startswith("#") and len(term) > 1 else term for term in query.split()
    )


def like_pattern(term: str) -> str:
    """把用户输入当作字面文本，避免 % 和 _ 扩大搜索范围。"""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def contains(expression: object, term: str) -> ColumnElement[bool]:
    return func.lower(cast(expression, Text)).like(like_pattern(term.lower()), escape="\\")


def label_selected(term: str, *labels: str) -> bool:
    """显示文案包含关键词时，用对应的结构化条件参与搜索。"""
    lowered = term.lower()
    return any(lowered in label.lower() for label in labels)
