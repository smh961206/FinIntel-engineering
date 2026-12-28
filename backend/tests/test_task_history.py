import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from finintel.db.models import DocumentVersion
from finintel.runtime.terminal_runs import verified
from finintel.task_stages import task_stage
from finintel.timeline.progress import _summary_task
from finintel.transcription.reading_layout import SourceLine, input_digest
from finintel.transcription.reading_query import checked_window


@pytest.mark.parametrize("readable", [True, False])
def test_published_before_older_uncertainty_requires_verified_current_report(
    readable: bool,
) -> None:
    db = AsyncMock()
    none = MagicMock()
    none.first.return_value = None
    old, new = uuid4(), uuid4()
    db.execute.side_effect = [
        none,
        [(new, "SUCCESS", None, "published"), (old, "RECONCILING", None, "chapters")],
    ]
    with patch("finintel.timeline.progress._current_summary", new=AsyncMock(return_value=readable)):
        result = asyncio.run(_summary_task(db, uuid4(), session=uuid4()))
    assert result
    assert result[0] == (new if readable else old)


def test_stage_and_receipts() -> None:
    assert (
        task_stage(
            "live.summary",
            {"semantic_inputs": {"code": "PT-010", "timeline_rebuild": str(uuid4())}},
        )
        == "live.topics"
    )
    assert task_stage("live.summary", {"semantic_inputs": {"code": "PT-010"}}) == "live.summary"
    assert verified("settled", ["reported", "reconciled"])
    assert verified("released", [])
    assert not verified("settled", [])
    assert not verified("submitted", ["reported"])
    assert not verified("released", ["reported"])
    assert not verified("settled", ["unknown"])


def test_legacy_breaks_preserve_source_and_require_same_input() -> None:
    line = SourceLine(
        id=uuid4(),
        part_no=1,
        sequence_no=0,
        start_ms=0,
        end_ms=1000,
        precision="SEGMENT",
        raw_version_id=uuid4(),
        corrected_version_id=None,
        anchor_id=uuid4(),
        text="甲，乙。丙",
    )
    snapshot = (line,)
    data = {"sentence_ends": [2, 4], "paragraph_ends": [2]}
    layout = DocumentVersion(
        id=uuid4(),
        origin="ai",
        input_hash=input_digest(snapshot),
        payload={"simulated": False, "annotations": {str(line.id): data}},
    )
    breaks = checked_window(snapshot, 0, layout, model_verified=True)[line.id][1]
    assert breaks.source == "deterministic"
    assert breaks.sentence_ends == [4, 5]
    assert breaks.paragraph_ends == [5]
    assert data["sentence_ends"] == [2, 4]
    assert data["paragraph_ends"] == [2]
    assert not checked_window(snapshot, 0, layout, model_verified=False)
    layout.origin = "system"
    system = checked_window(snapshot, 0, layout, model_verified=False)[line.id][1]
    assert system == breaks
    layout.payload["boundary_after"] = "invalid"
    assert not checked_window(snapshot, 0, layout, model_verified=False)
    del layout.payload["boundary_after"]
    layout.agent_run_id = uuid4()
    assert not checked_window(snapshot, 0, layout, model_verified=False)
    layout.origin = "ai"
    data.update(sentence_ends=[20], paragraph_ends=[])
    assert not checked_window(snapshot, 0, layout, model_verified=True)
    layout.input_hash = "stale"
    data.update(sentence_ends=[4])
    assert not checked_window(snapshot, 0, layout, model_verified=True)


def test_legacy_page_requires_all_version_ids_and_ordered_anchors() -> None:
    from finintel.runtime.summary_receipts import anchor_hash, included
    from finintel.timeline.coverage import Line

    lines = tuple(
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            start_ms=i,
            end_ms=i + 1,
            precision="SEGMENT",
            raw_text="原稿",
            text="校对",
        )
        for i in range(2)
    )
    keys = {anchor_hash(line): i for i, line in enumerate(lines)}
    versions = sorted(
        str(v) for line in lines for v in (line.raw_version_id, line.corrected_version_id)
    )
    manifest = {"input_version_ids": versions, "anchors": {"count": 2, "hashes": list(keys)}}
    assert included(manifest, keys, lines)
    assert not included({**manifest, "input_version_ids": versions[:-1]}, keys, lines)
    assert not included(
        {**manifest, "anchors": {"count": 2, "hashes": list(keys)[::-1]}}, keys, lines
    )
    assert not included(
        {**manifest, "anchors": {"count": 2, "hashes": list(keys)[:1]}}, keys, lines
    )
