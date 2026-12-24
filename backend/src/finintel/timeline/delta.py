"""PT-003 已校验增量的纯归约，证据与时间均由宿主提供。"""

import re
from dataclasses import dataclass, replace
from typing import Any, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .gap_policy import MAX_BRIDGEABLE_GAP_MS


class TimelineOperationError(ValueError):
    """仅含固定错误分类，不包含模型输出或数据库参数。"""


class Gap(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    start_ms: int = Field(ge=0)
    end_ms: int
    reason: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        if self.start_ms >= self.end_ms:
            raise ValueError("缺口区间无效")
        return self


class Batch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    session_id: UUID
    fence: int = Field(gt=0)
    anchor_ids: tuple[UUID, ...]
    delta: dict[str, Any]
    missing_ranges: tuple[Gap, ...] = ()
    corrected: dict[UUID, UUID] = Field(default_factory=dict)
    entity_hash: str | None = None
    # 普通批次沿用原序列化和业务幂等键。
    rebuild_entities: bool = Field(default=False, strict=True, exclude_if=lambda flag: not flag)


@dataclass(frozen=True)
class Evidence:
    version_id: UUID
    part_no: int
    start_ms: int
    end_ms: int


def _hard_gaps(gaps: tuple[Gap, ...]) -> tuple[Gap, ...]:
    """短暂空档允许被一个总结引用跨越，原始缺口仍保留在版本输入中。"""
    return tuple(gap for gap in gaps if gap.end_ms - gap.start_ms > MAX_BRIDGEABLE_GAP_MS)


@dataclass(frozen=True)
class Entry:
    key: UUID
    heading: str
    summary: str
    state: str
    anchors: tuple[UUID, ...]

    def bounds(self, evidence: dict[UUID, Evidence], gaps: tuple[Gap, ...]) -> tuple[int, int, int]:
        if not self.anchors or any(key not in evidence for key in self.anchors):
            raise ValueError("存在未授权或未登记的锚点")
        refs = [evidence[key] for key in self.anchors]
        if len({ref.part_no for ref in refs}) != 1:
            raise ValueError("主题不能跨分 P")
        start = min(ref.start_ms for ref in refs)
        end = max(ref.end_ms for ref in refs)
        if any(start < gap.end_ms and end > gap.start_ms for gap in _hard_gaps(gaps)):
            raise ValueError("主题跨越缺口，须拆分")
        return refs[0].part_no, start, end


def _entry(item: dict[str, Any], before: tuple[Entry, ...] = (), key: UUID | None = None) -> Entry:
    if item["state"] != "closed" and any(old.state == "closed" for old in before):
        raise ValueError("已关闭主题不能再打开")
    refs = [a for old in before for a in old.anchors]
    refs.extend(UUID(a) for a in item["anchor_refs"])
    return Entry(
        key or uuid4(), item["heading"], item["summary"], item["state"], tuple(dict.fromkeys(refs))
    )


def split_across_gaps(batch: Batch, evidence: dict[UUID, Evidence]) -> Batch:
    """发布前按缺口切开跨缺口主题，避免先失败再降级摘录。"""

    hard = _hard_gaps(batch.missing_ranges)

    def groups(refs: list[UUID]) -> list[list[UUID]]:
        ordered = sorted(
            (ref for ref in refs if ref in evidence),
            key=lambda ref: (evidence[ref].start_ms, evidence[ref].end_ms),
        )
        parts: list[list[UUID]] = []
        for ref in ordered:
            item = evidence[ref]
            if parts:
                prev = evidence[parts[-1][-1]]
                crossed = any(
                    prev.start_ms < gap.end_ms
                    and item.end_ms > gap.start_ms
                    and prev.end_ms <= gap.start_ms
                    for gap in hard
                )
                if not crossed:
                    parts[-1].append(ref)
                    continue
            parts.append([ref])
        return parts or [refs]

    operations: list[dict[str, object]] = []
    for op in batch.delta.get("operations", []):
        entry = op.get("entry")
        if op.get("op") not in ("APPEND", "UPDATE") or not isinstance(entry, dict):
            operations.append(op)
            continue
        refs = [UUID(str(item)) for item in entry.get("anchor_refs", [])]
        chunks = groups(refs)
        if len(chunks) <= 1:
            operations.append(op)
            continue
        for index, chunk in enumerate(chunks):
            piece = {
                **entry,
                "anchor_refs": [str(item) for item in chunk],
                "state": "closed",
            }
            if op.get("op") == "UPDATE" and index == 0:
                operations.append({**op, "entry": piece})
            else:
                operations.append(
                    {
                        "op": "APPEND",
                        "local_key": f"{op.get('local_key') or op.get('entry_ref')}-{index}",
                        "entry": piece,
                    }
                )
    return batch.model_copy(update={"delta": {**batch.delta, "operations": operations}})


def split_base_across_gaps(
    base: tuple[Entry, ...], evidence: dict[UUID, Evidence], gaps: tuple[Gap, ...]
) -> tuple[tuple[Entry, ...], dict[str, list[str]]]:
    """关场后补记的缺口只切开已发布主题，不改历史版本。"""
    ranged = Batch(
        session_id=uuid4(),
        fence=1,
        anchor_ids=(),
        delta={"base_version_ref": None, "operations": [], "continuity_notes": []},
        missing_ranges=gaps,
    )
    split: list[Entry] = []
    mapping: dict[str, list[str]] = {}
    for entry in base:
        parts = split_across_gaps(
            ranged.model_copy(
                update={
                    "delta": {
                        "operations": [
                            {
                                "op": "APPEND",
                                "local_key": str(entry.key),
                                "entry": {
                                    "heading": entry.heading,
                                    "summary": entry.summary,
                                    "state": "closed",
                                    "anchor_refs": [str(anchor) for anchor in entry.anchors],
                                },
                            }
                        ]
                    }
                }
            ),
            evidence,
        ).delta["operations"]
        if len(parts) <= 1:
            split.append(entry)
            continue
        keys = []
        for index, part in enumerate(parts):
            key = entry.key if index == 0 else uuid4()
            keys.append(str(key))
            split.append(
                Entry(
                    key,
                    entry.heading,
                    entry.summary,
                    "closed",
                    tuple(UUID(str(item)) for item in part["entry"]["anchor_refs"]),
                )
            )
        mapping[str(entry.key)] = keys
    return tuple(split), mapping


def reduce_delta(
    base: tuple[Entry, ...], batch: Batch, evidence: dict[UUID, Evidence]
) -> tuple[list[Entry], dict[str, list[str]]]:
    entries = list(base)
    local: set[str] = set()
    mapping: dict[str, list[str]] = {}

    def index(ref: str) -> int:
        for i, item in enumerate(entries):
            if str(item.key) == ref:
                return i
        raise ValueError("主题不在当前版本中")

    for op in batch.delta["operations"]:
        kind = op["op"]
        if kind == "APPEND":
            if op["local_key"] in local:
                raise ValueError("重复 local_key")
            local.add(op["local_key"])
            entries.append(_entry(op["entry"]))
            continue
        if kind == "MERGE":
            positions = [index(ref) for ref in op["entry_refs"]]
            if len(positions) < 2 or len(set(positions)) != len(positions):
                raise ValueError("合并主题必须互异")
            before = tuple(entries[i] for i in sorted(positions))
            merged = _entry(op["entry"], before)
            for item in before:
                mapping[str(item.key)] = [str(merged.key)]
                entries.remove(item)
            entries.insert(min(positions), merged)
            continue
        if kind not in ("UPDATE", "EXTEND", "CLOSE", "SPLIT"):
            raise ValueError("本批不支持情报、预测或核验提案")
        pos = index(op["entry_ref"])
        old = entries[pos]
        if kind == "CLOSE":
            entries[pos] = replace(old, state="closed")
        elif kind == "UPDATE":
            entries[pos] = _entry(op["entry"], (old,), old.key)
        elif kind == "EXTEND":
            if old.state == "closed":
                raise ValueError("不能延伸已关闭主题")
            refs = tuple(UUID(a) for a in op["anchor_refs"])
            entries[pos] = replace(old, anchors=tuple(dict.fromkeys(old.anchors + refs)))
        else:
            parts = [_entry(item) for item in op["entries"]]
            if old.state == "closed" and any(part.state != "closed" for part in parts):
                raise ValueError("拆分不能重开主题")
            if not set(old.anchors).issubset(a for part in parts for a in part.anchors):
                raise ValueError("拆分丢失原证据")
            mapping[str(old.key)] = [str(part.key) for part in parts]
            entries[pos : pos + 1] = parts
    for entry in entries:
        entry.bounds(evidence, batch.missing_ranges)
    return entries, mapping


def shared_subject(left: Entry, right: Entry) -> bool:
    """相邻标题忽略栏目名。只接受两段正文均出现的具体短语，不按公共前缀聚合。"""
    if left.heading.strip() == right.heading.strip():
        return True

    def phrases(entry: Entry) -> set[str]:
        title = re.split("[：:]", entry.heading, maxsplit=1)[-1]
        return {
            part
            for part in re.split("[与和、，。；： ]", title)
            if len(part) >= 4 and part in entry.summary
        }

    # 要求较短的完整分句同时出现在另一标题及摘要，避免单纯数字子串误合并。
    for first, second in ((left, right), (right, left)):
        for part in phrases(first):
            pattern = r"(?<![0-9.])" + re.escape(part) + r"(?![0-9.])"
            if (
                not part.isdigit()
                and re.search(pattern, second.heading)
                and re.search(pattern, second.summary)
            ):
                return True
    return False


def consolidate_tail(
    base: tuple[Entry, ...], entries: list[Entry], batch: Batch, evidence: dict[UUID, Evidence]
) -> list[Entry]:
    """仅整理向前追加的实时主题。已发布的键和旧版本保持稳定。"""
    if not entries or any(
        op["op"] not in {"APPEND", "CLOSE", "UPDATE", "EXTEND"} for op in batch.delta["operations"]
    ):
        return entries
    gaps = batch.missing_ranges
    tail = entries[: len(base)]
    boundary = max((e.bounds(evidence, gaps)[::2] for e in base), default=(0, 0))
    if any((evidence[a].part_no, evidence[a].start_ms) < boundary for a in batch.anchor_ids):
        return entries
    for item in entries[len(base) :]:
        part, start, end = item.bounds(evidence, gaps)
        if (part, start) < boundary:
            return entries
        boundary = (part, end)
        if tail and (
            tail[-1].state == "open" or (len(tail) > len(base) and item.state == "closed")
        ):
            prev = tail[-1]
            prior_part, _, stop = prev.bounds(evidence, gaps)
            if (prior_part, stop) > (part, start):
                return entries
            if (prior_part, stop) == (part, start) and shared_subject(prev, item):
                summary = prev.summary
                if item.summary.strip() not in (s.strip() for s in summary.splitlines()):
                    summary += "\n" + item.summary
                if len(summary) <= 4000:
                    tail[-1] = replace(
                        prev, summary=summary, state=item.state, anchors=prev.anchors + item.anchors
                    )
                    continue
            tail[-1] = replace(prev, state="closed")
        tail.append(item)
    return tail
