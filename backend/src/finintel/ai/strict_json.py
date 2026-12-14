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
    except (json.JSONDecodeError, DuplicateJSONKey, NonFiniteJSONNumber) as error:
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
