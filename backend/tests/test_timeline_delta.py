from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from finintel.ai.resources import AIResources
from finintel.runtime.worker import ExecutionContext, WorkerExecutionError
from finintel.timeline import Batch, Gap, TimelineHandler, timeline_draft
from finintel.timeline.delta import (
    Entry,
    Evidence,
    reduce_delta,
    split_across_gaps,
    split_base_across_gaps,
)

A, B = uuid4(), uuid4()
REFS = {A: Evidence(uuid4(), 1, 0, 600), B: Evidence(uuid4(), 1, 700, 900)}
FIRST = Entry(uuid4(), "主题", "摘要", "open", (A,))
SECOND = Entry(uuid4(), "主题二", "更多", "open", (B,))


def entry(anchor: UUID) -> dict[str, Any]:
    return {"heading": "新主题", "summary": "新摘要", "state": "open", "anchor_refs": [str(anchor)]}


def batch(*operations: dict[str, Any]) -> Batch:
    return Batch(
        session_id=uuid4(),
        fence=1,
        anchor_ids=(A, B),
        delta={"base_version_ref": None, "operations": list(operations), "continuity_notes": []},
    )


def test_append_schema_and_dedup() -> None:
    data = batch({"op": "APPEND", "local_key": "a", "entry": entry(A)})
    entries, _ = reduce_delta((), data, REFS)
    assert entries[0].anchors == (A,)
    content = uuid4()
    draft = timeline_draft(content, data)
    assert draft.idempotency_key() == timeline_draft(content, data).idempotency_key()
    assert draft.idempotency_key() != timeline_draft(uuid4(), data).idempotency_key()
    handler = TimelineHandler(AIResources(Path(__file__).resolve().parents[2]), MagicMock())
    context = MagicMock(spec=ExecutionContext)
    context.task_kind = draft.kind
    context.manifest = draft.manifest()
    assert handler.validate(context).delta
    context.manifest["timeline_batch"]["delta"]["operations"][0]["entry"]["start_ms"] = 100
    with pytest.raises(WorkerExecutionError, match="结构无效"):
        handler.validate(context)


def test_close_is_monotone_and_update_retains_evidence() -> None:
    update = {"op": "UPDATE", "entry_ref": str(FIRST.key), "entry": entry(B)}
    close = {"op": "CLOSE", "entry_ref": str(FIRST.key)}
    rows, _ = reduce_delta((FIRST,), batch(update, close), REFS)
    assert rows[0].state == "closed"
    assert rows[0].anchors == (A, B)
    assert rows[0].bounds(REFS, ()) == (1, 0, 900)
    with pytest.raises(ValueError, match="再打开"):
        reduce_delta((FIRST,), batch(close, update), REFS)
    assert FIRST.state == "open"


def test_extend_across_gap_and_wrong_part() -> None:
    data = batch({"op": "EXTEND", "entry_ref": str(FIRST.key), "anchor_refs": [str(B)]})
    gap = Gap(start_ms=600, end_ms=35_000, reason="等待")
    with pytest.raises(ValueError, match="跨越缺口"):
        reduce_delta((FIRST,), data.model_copy(update={"missing_ranges": (gap,)}), REFS)
    with pytest.raises(ValueError, match="跨分"):
        reduce_delta((FIRST,), data, {A: REFS[A], B: Evidence(uuid4(), 2, 700, 900)})
    with pytest.raises(ValueError, match="锚点"):
        reduce_delta((FIRST,), data, {A: REFS[A]})


def test_merge_split_and_evidence_protection() -> None:
    keys = [str(FIRST.key), str(SECOND.key)]
    merged, mapping = reduce_delta(
        (FIRST, SECOND), batch({"op": "MERGE", "entry_refs": keys, "entry": entry(A)}), REFS
    )
    merged_id = str(merged[0].key)
    assert mapping == {key: [merged_id] for key in keys}
    assert merged[0].anchors == (A, B)
    split = {"op": "SPLIT", "entry_ref": merged_id, "entries": [entry(A), entry(B)]}
    rows, links = reduce_delta(tuple(merged), batch(split), REFS)
    assert links == {merged_id: [str(row.key) for row in rows]}
    with pytest.raises(ValueError, match="丢失"):
        reduce_delta(tuple(merged), batch({**split, "entries": [entry(A), entry(A)]}), REFS)


def test_reject_ambiguous_or_unsupported_operations() -> None:
    append = {"op": "APPEND", "local_key": "a", "entry": entry(A)}
    with pytest.raises(ValueError, match="重复"):
        reduce_delta((), batch(append, append), REFS)
    with pytest.raises(ValueError, match="不支持"):
        reduce_delta((), batch(append, {"op": "REQUEST_VERIFY", "claim_ref": "a"}), REFS)
    with pytest.raises(ValueError, match="当前版本"):
        reduce_delta((), batch({"op": "CLOSE", "entry_ref": str(FIRST.key)}), REFS)


def test_all_supported_operations_follow_pt003() -> None:
    handler = TimelineHandler(AIResources(Path(__file__).resolve().parents[2]), MagicMock())
    ref = str(FIRST.key)
    sample = batch(
        {"op": "APPEND", "local_key": "a", "entry": entry(A)},
        {"op": "UPDATE", "entry_ref": ref, "entry": entry(B)},
        {"op": "EXTEND", "entry_ref": ref, "anchor_refs": [str(B)]},
        {"op": "CLOSE", "entry_ref": ref},
        {"op": "MERGE", "entry_refs": [ref, str(SECOND.key)], "entry": entry(A)},
        {"op": "SPLIT", "entry_ref": ref, "entries": [entry(A), entry(B)]},
    )
    # 每项只核对结构。引用、状态与顺序规则由独立归约测试覆盖。
    for operation in sample.delta["operations"]:
        handler.validator.validate(batch(operation).delta)


def test_no_implicit_fill_across_hole() -> None:
    from finintel.timeline.revision import covers

    waiting = Gap(start_ms=0, end_ms=900, reason="等待识别")
    assert not covers(waiting, [REFS[A], REFS[B]])
    assert covers(waiting, [REFS[B], Evidence(uuid4(), 1, 600, 700), REFS[A]])


def test_live_tail_deduplicates_closes_and_preserves_history() -> None:
    from finintel.timeline.delta import consolidate_tail

    data = batch({"op": "APPEND", "local_key": "b", "entry": entry(B)}).model_copy(
        update={"anchor_ids": (B,)}
    )
    refs = {**REFS, B: Evidence(uuid4(), 1, 600, 900)}
    same = Entry(uuid4(), FIRST.heading, FIRST.summary, "open", (B,))
    merged = consolidate_tail((FIRST,), [FIRST, same], data, refs)
    assert merged == [Entry(FIRST.key, FIRST.heading, FIRST.summary, "open", (A, B))]
    more = Entry(uuid4(), FIRST.heading, "补充", "closed", (B,))
    assert consolidate_tail((FIRST,), [FIRST, more], data, refs) == [
        Entry(FIRST.key, FIRST.heading, "摘要\n补充", "closed", (A, B))
    ]
    for row, sources in (
        (SECOND, refs),
        (same, REFS),
        (same, {**refs, B: Evidence(uuid4(), 2, 600, 900)}),
    ):
        closed, new = consolidate_tail((FIRST,), [FIRST, row], data, sources)
        assert closed.state == "closed"
        assert new == row
    assert consolidate_tail(
        (SECOND,), [SECOND, FIRST], data.model_copy(update={"anchor_ids": (A,)}), refs
    ) == [SECOND, FIRST]
    assert FIRST.state == "open"


def test_adjacent_shared_subject_requires_two_sources() -> None:
    from finintel.timeline.delta import consolidate_tail, shared_subject

    left = Entry(
        uuid4(), "直播闲谈：被批卖35元书与收入正循环", "主播回应卖35元书。", "closed", (A,)
    )
    right = Entry(uuid4(), "直播闲谈：35元书与用券后价格", "35元书可以用券。", "closed", (B,))
    other = Entry(uuid4(), "直播闲谈：135元书与用券后价格", "135元书可以用券。", "closed", (B,))
    assert shared_subject(left, right)
    assert not shared_subject(left, other)
    refs = {**REFS, B: Evidence(uuid4(), 1, 600, 900)}
    merged = consolidate_tail((), [left, right], batch({"op": "APPEND"}), refs)
    assert len(merged) == 1
    assert merged[0].anchors == (A, B)
    assert merged[0].state == "closed"
    assert left.summary in merged[0].summary
    assert right.summary in merged[0].summary


def test_split_across_gaps_breaks_crossing_append() -> None:
    hard_refs = {A: REFS[A], B: Evidence(uuid4(), 1, 35_000, 35_300)}
    data = batch(
        {
            "op": "APPEND",
            "local_key": "cross",
            "entry": {
                "heading": "跨缺口",
                "summary": "前后两段",
                "state": "open",
                "anchor_refs": [str(A), str(B)],
            },
        }
    ).model_copy(update={"missing_ranges": (Gap(start_ms=600, end_ms=35_000, reason="MEDIA_GAP"),)})
    split = split_across_gaps(data, hard_refs)
    assert [op["op"] for op in split.delta["operations"]] == ["APPEND", "APPEND"]
    assert split.delta["operations"][0]["entry"]["anchor_refs"] == [str(A)]
    assert split.delta["operations"][1]["entry"]["anchor_refs"] == [str(B)]
    entries, _ = reduce_delta((), split, hard_refs)
    assert [entry.anchors for entry in entries] == [(A,), (B,)]
    base, mapping = split_base_across_gaps(
        (Entry(uuid4(), "跨缺口", "前后两段", "open", (A, B)),),
        hard_refs,
        (Gap(start_ms=600, end_ms=35_000, reason="MEDIA_GAP"),),
    )
    assert [entry.anchors for entry in base] == [(A,), (B,)]
    assert all(entry.state == "closed" for entry in base)
    assert len(mapping) == 1


def test_short_gap_can_share_one_topic_without_hiding_original_gap() -> None:
    gap = Gap(start_ms=600, end_ms=700, reason="MEDIA_DISCONTINUITY")
    data = batch(
        {
            "op": "APPEND",
            "local_key": "bridge",
            "entry": {
                "heading": "短暂缓冲",
                "summary": "前后两段属于同一主题",
                "state": "open",
                "anchor_refs": [str(A), str(B)],
            },
        }
    ).model_copy(update={"missing_ranges": (gap,), "anchor_ids": (A, B)})
    entries, _ = reduce_delta((), data, REFS)
    assert entries[0].anchors == (A, B)
    assert data.missing_ranges == (gap,)
