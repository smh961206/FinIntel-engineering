import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.runtime.api import _task_outcome
from finintel.runtime.service import TaskRuntime, TaskView


def _runtime(partial: bool, gaps: list[dict[str, object]]) -> Mock:
    runtime = Mock(spec=TaskRuntime)
    runtime.database = Mock()
    session = AsyncMock()
    runtime.database.session.return_value = session
    result = Mock()
    result.one_or_none.return_value = (partial, gaps)
    session.__aenter__.return_value.execute.return_value = result
    return runtime


def _view() -> Mock:
    view = Mock(spec=TaskView)
    view.task.state = "PARTIAL_SUCCESS"
    view.task.kind = "live.summary"
    version_id = uuid4()
    view.task.result_manifest = {"result_version_ids": [str(version_id)]}
    view.context.result_detail.version_id = version_id
    return view


def test_partial_coverage_is_reported_separately_from_execution_success() -> None:
    runtime = _runtime(
        True,
        [
            {
                "reason": "MEDIA_DISCONTINUITY",
                "start_ms": 129112,
                "end_ms": 135559,
                "precision": "SEGMENT",
            },
            {"reason": "AUDIO_MISSING", "start_ms": 199626, "end_ms": 199642},
        ],
    )
    outcome = asyncio.run(_task_outcome(runtime, _view()))
    assert outcome is not None
    assert outcome.execution_state == "SUCCEEDED"
    assert outcome.coverage_state == "PARTIAL"
    assert [gap.reason for gap in outcome.coverage_gaps] == [
        "MEDIA_DISCONTINUITY",
        "AUDIO_MISSING",
    ]


def test_partial_success_without_published_coverage_keeps_legacy_semantics() -> None:
    view = _view()
    view.task.result_manifest = {"result_version_ids": []}
    view.context = None
    runtime = _runtime(False, [])
    assert asyncio.run(_task_outcome(runtime, view)) is None
    runtime.database.session.assert_not_called()


@pytest.mark.parametrize("kind", ["live.summary", "live.partial_report"])
def test_only_verified_report_versions_can_show_complete_coverage(kind: str) -> None:
    view = _view()
    view.task.kind = kind
    runtime = _runtime(False, [])
    result = asyncio.run(_task_outcome(runtime, view))
    assert result is not None
    assert result.coverage_state == "COMPLETE"
    assert not result.coverage_gaps
    view.context.result_detail = None
    assert asyncio.run(_task_outcome(runtime, view)) is None
    runtime.database.session.assert_called_once()


def test_report_index_does_not_inherit_coverage_and_invalid_gaps_are_not_displayed() -> None:
    view = _view()
    view.task.kind = "live.partial_report.index"
    runtime = _runtime(True, [{"reason": "AUDIO_MISSING"}])
    assert asyncio.run(_task_outcome(runtime, view)) is None
    runtime.database.session.assert_not_called()
    view.task.kind = "live.summary"
    assert asyncio.run(_task_outcome(runtime, view)) is None
