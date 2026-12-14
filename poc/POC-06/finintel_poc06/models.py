from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"timezone is required: {value}")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RawChunk:
    chunk_id: str
    logical_content_id: str
    source_content_id: str
    creator: str
    platform: str
    published_at: datetime
    available_at: datetime
    body: str


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    chunk_id: str
    logical_content_id: str
    source_content_id: str
    creator: str
    platform: str
    published_at: datetime
    available_at: datetime
    body: str
    segmented_text: str
    exact_tokens: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QueryFilter:
    creators: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    published_from: datetime | None = None
    published_to: datetime | None = None
    as_of: datetime | None = None


@dataclass(frozen=True, slots=True)
class EvalQuery:
    query_id: str
    text: str
    gold_logical_ids: tuple[str, ...]
    kind: str
    filters: QueryFilter = QueryFilter()


@dataclass(frozen=True, slots=True)
class RankedHit:
    chunk_id: str
    logical_content_id: str
    source_content_id: str
    creator: str
    platform: str
    body: str
    score: float
    channel: str


@dataclass(frozen=True, slots=True)
class FusedHit:
    logical_content_id: str
    chunk_id: str
    creator: str
    body: str
    score: float
    sources: tuple[tuple[str, str], ...]
    contributions: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class QueryPlan:
    query_id: str
    plan: str
    used_indexes: tuple[str, ...]
    seq_scan_nodes: int
