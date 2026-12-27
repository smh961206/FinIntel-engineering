"""Strict JSON parsing for model and tool boundaries."""

from __future__ import annotations

import json
import math
from typing import Any

from finintel.ai.errors import StrictJSONError


class DuplicateJSONKey(ValueError):
    pass


class NonFiniteJSONNumber(ValueError):
    pass


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJSONKey(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise NonFiniteJSONNumber(f"non-finite JSON number: {value}")


def _object_boundary_error(raw: str, error: json.JSONDecodeError) -> str:
    """仅诊断外层对象的边界。不得将试解析结果作为模型决策返回。"""
    if not raw.lstrip().startswith("{"):
        return ""
    if error.msg == "Extra data":
        if raw[error.pos :].rstrip(" \t\r\n") == "}":
            return "，最外层对象结束后多出一个右花括号 }"
        return "，最外层对象结束后还有非空白内容"
    if error.pos != len(raw) or error.msg != "Expecting ',' delimiter":
        return ""
    # JSON 字符串中也可能有花括号，不能直接计数。只验证缺一个闭合符的情况。
    try:
        json.loads(
            raw + "}", object_pairs_hook=_object_without_duplicates, parse_constant=_reject_constant
        )
    except ValueError:
        return ""
    return "，最外层对象末尾缺少一个右花括号 }"


def parse_strict_json(raw: str, *, max_chars: int = 2_000_000) -> Any:
    if not raw.strip():
        raise StrictJSONError("model output is empty")
    if len(raw) > max_chars:
        raise StrictJSONError("model output exceeds the configured character limit")
    try:
        value = json.loads(
            raw,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as error:
        detail = _object_boundary_error(raw, error)
        raise StrictJSONError(f"model output is not strict JSON: {error}{detail}") from error
    except (DuplicateJSONKey, NonFiniteJSONNumber) as error:
        raise StrictJSONError(f"model output is not strict JSON: {error}") from error
    _assert_finite(value)
    return value


def _assert_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise StrictJSONError("model output contains a non-finite number")
    if isinstance(value, list):
        for item in value:
            _assert_finite(item)
    elif isinstance(value, dict):
        for item in value.values():
            _assert_finite(item)


def strict_dumps(value: object) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise StrictJSONError(f"value cannot be serialized as strict JSON: {error}") from error


__all__ = [
    "DuplicateJSONKey",
    "NonFiniteJSONNumber",
    "parse_strict_json",
    "strict_dumps",
]
