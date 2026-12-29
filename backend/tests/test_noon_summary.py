"""两份分章汇编只补概览和详述。"""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from finintel.db.models import Task
from finintel.timeline.noon_summary import BASES, _next
from finintel.timeline.quality_outline import Outline
from finintel.timeline.summary_tasks import WORKFLOW
from test_summary_stage_recovery import _chapter, _fixture, _task


@pytest.mark.parametrize("sid", BASES)
def test_only_synthesis(sid: UUID) -> None:
    frozen = _fixture(3)
    frozen = replace(frozen, coverage=frozen.coverage.model_copy(update={"session_id": sid}))
    base = BASES[sid]
    output = _chapter([str(line.anchor_id) for line in frozen.coverage.lines])
    outline = Outline(uuid4(), (output,), (output,))
    source = Task(id=uuid4(), input_manifest={"semantic_inputs": outline.identity()})
    with pytest.raises(ValueError, match="分章不匹配"):
        _next(frozen, uuid4(), source, outline, [])
    with pytest.raises(ValueError, match="分章不匹配"):
        _next(frozen, base, source, replace(outline, version=uuid4()), [])
    first = _next(frozen, base, source, outline, [])
    assert first
    assert first.leaf_chapters == (output,)
    assert first.draft.semantic_inputs["request_key"] == "overview:0"
    assert "quality_batch" not in first.draft.manifest()
    task = _task(first, "FAILED")
    with pytest.raises(ValueError, match="停止接续"):
        _next(frozen, base, source, outline, [task])
    task.state = "SUCCESS"
    run = str(uuid4())
    step = {"digest": frozen.digest, "output": output, "run_id": run, "repair_attempts": 1}
    task.result_manifest = {
        "output": output,
        "run_ids": [run],
        "workflows": {WORKFLOW: {"steps": {"overview:0": step}}},
    }
    final = _next(frozen, base, source, outline, [task])
    assert final
    assert final.overview == output
    assert final.draft.semantic_inputs["request_key"] == "detail:0"
    assert not final.draft.semantic_inputs["repair_available"]
    end = _task(final, "SUCCESS")
    end.result_manifest = {"result_version_ids": [str(uuid4())]}
    assert _next(frozen, base, source, outline, [task, end]) is None
