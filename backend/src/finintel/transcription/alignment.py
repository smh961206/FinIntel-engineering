"""只读本机对齐缓存。任何来源变更、损坏或缺失均保留原始分片时间。"""

import hashlib
import json
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field

CACHE = Path("/data/exports/align-v2")
MODEL_REV = "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb"


class TranscriptWordTime(BaseModel):
    offset: int = Field(ge=0)
    until: int = Field(ge=1)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=1)


def read_alignment(
    content: UUID, segment: UUID, raw: UUID, corrected: UUID | None, start: int, end: int, text: str
) -> list[TranscriptWordTime]:
    identity = [
        str(content),
        str(segment),
        str(raw),
        str(corrected) if corrected else None,
        start,
        end,
        text,
    ]
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    path = CACHE / (key + ".json")
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
            return []
        data = json.loads(path.read_bytes())
        if (
            not isinstance(data, dict)
            or data.get("key") != key
            or data.get("revision") != MODEL_REV
        ):
            return []
        spans = data.get("words")
        if not isinstance(spans, list) or len(spans) > 430:
            return []
        cursor = 0
        previous = start
        result = []
        for item in spans:
            if (
                not isinstance(item, list)
                or len(item) != 4
                or any(type(n) is not int for n in item)
            ):
                return []
            offset, until, a, b = item
            if not (
                cursor <= offset < until <= len(text)
                and previous <= a < b <= end
                and 40 <= b - a <= 2400
            ):
                return []
            result.append(TranscriptWordTime(offset=offset, until=until, start_ms=a, end_ms=b))
            cursor, previous = until, b
        return result
    except (ValueError, OSError, RecursionError):
        return []
