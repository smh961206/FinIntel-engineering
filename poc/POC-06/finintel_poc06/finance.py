from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

import jieba

from finintel_poc06.models import FusedHit, RankedHit

FINANCE_TERMS = (
    "科创50",
    "新国九条",
    "十五五",
    "以旧换新",
    "低空经济",
    "具身智能",
    "自由现金流",
    "北向资金",
    "毛利率",
    "净息差",
    "现金分红率",
    "资本开支",
)

_TOKEN_RE = re.compile(r"[a-z0-9\u4e00-\u9fff]+")
_EXACT_CODE_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")
_EXACT_NUMBER_RE = re.compile(
    r"(?<![\d.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:%|％|个百分点|亿元|万元|万辆|万吨|亿美元|美元|元|倍)"
)
_EXACT_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)")


class FinanceTokenizer:
    """Deterministic Chinese search tokenizer with a small finance lexicon."""

    def __init__(self) -> None:
        self._tokenizer = jieba.Tokenizer()
        self._tokenizer.initialize()
        for term in FINANCE_TERMS:
            self._tokenizer.add_word(term, freq=200_000)

    def segment(self, text: str) -> tuple[str, ...]:
        normalized = unicodedata.normalize("NFKC", text).lower()
        values: list[str] = []
        seen: set[str] = set()
        for raw in self._tokenizer.lcut_for_search(normalized, HMM=False):
            token = raw.strip()
            if not token or not _TOKEN_RE.fullmatch(token):
                continue
            if token not in seen:
                seen.add(token)
                values.append(token)
        return tuple(values)

    def segmented_text(self, text: str) -> str:
        return " ".join(self.segment(text))

    def exact_tokens(self, text: str) -> tuple[str, ...]:
        normalized = unicodedata.normalize("NFKC", text)
        values: list[str] = []
        seen: set[str] = set()

        def add(value: str) -> None:
            if value and value not in seen:
                seen.add(value)
                values.append(value)

        for match in _EXACT_CODE_RE.finditer(normalized):
            add(match.group(0))
        for match in _EXACT_NUMBER_RE.finditer(normalized):
            add(_canonical_number(match.group(0).replace(",", "").replace("％", "%")))
        for match in _EXACT_DATE_RE.finditer(normalized):
            add(f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}")
        for term in FINANCE_TERMS:
            if any(character.isdigit() for character in term) and term in normalized:
                add(term.lower())
        return tuple(values)


def _canonical_number(value: str) -> str:
    match = re.fullmatch(
        r"(\d+(?:\.\d+)?)(%|个百分点|亿元|万元|万辆|万吨|亿美元|美元|元|倍)", value
    )
    if not match or "." not in match.group(1):
        return value
    number = match.group(1).rstrip("0").rstrip(".")
    return f"{number}{match.group(2)}"


def build_tsquery(tokens: Iterable[str]) -> str:
    safe: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        normalized = unicodedata.normalize("NFKC", token).lower()
        if _TOKEN_RE.fullmatch(normalized) and normalized not in seen:
            seen.add(normalized)
            safe.append(f"'{normalized}'")
    return " | ".join(safe)


def rrf_fuse(
    channels: dict[str, list[RankedHit]],
    *,
    rank_constant: int = 60,
    channel_limit: int = 50,
    top_n: int = 20,
    max_per_creator: int | None = None,
) -> list[FusedHit]:
    """Fuse channel rankings by logical work without counting duplicates twice."""

    if rank_constant < 0:
        raise ValueError("rank_constant must be non-negative")
    if channel_limit < 1 or top_n < 1:
        raise ValueError("limits must be positive")
    if max_per_creator is not None and max_per_creator < 1:
        raise ValueError("max_per_creator must be positive")

    scores: dict[str, float] = {}
    contributions: dict[str, dict[str, float]] = {}
    representatives: dict[str, RankedHit] = {}
    sources: dict[str, set[tuple[str, str]]] = {}
    creator_by_logical: dict[str, str] = {}

    for channel_name, raw_hits in channels.items():
        distinct: list[RankedHit] = []
        seen_logical: set[str] = set()
        for hit in raw_hits:
            existing_creator = creator_by_logical.setdefault(hit.logical_content_id, hit.creator)
            if existing_creator != hit.creator:
                raise ValueError(
                    f"logical content {hit.logical_content_id} crossed creators: "
                    f"{existing_creator} != {hit.creator}"
                )
            sources.setdefault(hit.logical_content_id, set()).add(
                (hit.platform, hit.source_content_id)
            )
            if hit.logical_content_id in seen_logical:
                continue
            seen_logical.add(hit.logical_content_id)
            distinct.append(hit)
            if len(distinct) >= channel_limit:
                break

        for rank, hit in enumerate(distinct, start=1):
            logical_id = hit.logical_content_id
            contribution = 1.0 / (rank_constant + rank)
            scores[logical_id] = scores.get(logical_id, 0.0) + contribution
            channel_scores = contributions.setdefault(logical_id, {})
            channel_scores[channel_name] = channel_scores.get(channel_name, 0.0) + contribution
            current = representatives.get(logical_id)
            if current is None or (hit.score, hit.chunk_id) > (current.score, current.chunk_id):
                representatives[logical_id] = hit

    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    if max_per_creator is not None:
        selected: list[str] = []
        deferred: list[str] = []
        counts: dict[str, int] = {}
        for logical_id in ordered:
            creator = creator_by_logical[logical_id]
            if counts.get(creator, 0) < max_per_creator:
                selected.append(logical_id)
                counts[creator] = counts.get(creator, 0) + 1
            else:
                deferred.append(logical_id)
        ordered = (selected + deferred)[:top_n]
    else:
        ordered = ordered[:top_n]

    fused: list[FusedHit] = []
    for logical_id in ordered:
        representative = representatives[logical_id]
        fused.append(
            FusedHit(
                logical_content_id=logical_id,
                chunk_id=representative.chunk_id,
                creator=representative.creator,
                body=representative.body,
                score=scores[logical_id],
                sources=tuple(sorted(sources[logical_id])),
                contributions=tuple(sorted(contributions[logical_id].items())),
            )
        )
    return fused
