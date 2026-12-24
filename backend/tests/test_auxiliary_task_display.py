from types import SimpleNamespace
from uuid import uuid4

from finintel.runtime.task_context import _coverage_summary
from finintel.runtime.task_trace import _auxiliary_input_version_ids, _business_role


def test_auxiliary_relation_roles_cover_sources_and_index() -> None:
    assert (
        _business_role(
            "live_segment.classify_entities",
            "live_segment.classify_entities",
            "live_segment.correct",
            "live_segment.correct",
            "upstream",
        )
        == "source_corrections"
    )
    assert (
        _business_role(
            "live.partial_report",
            "live.partial_report",
            "live.partial_report.index",
            "live.partial_report.index",
            "downstream",
        )
        == "report_index"
    )
    assert (
        _business_role(
            "live.partial_report.index",
            "live.partial_report.index",
            "live.partial_report",
            "live.partial_report",
            "upstream",
        )
        == "source_report"
    )


def test_auxiliary_input_version_ids_are_whitelisted() -> None:
    corrected, report = uuid4(), uuid4()
    entity = SimpleNamespace(
        kind="live_segment.classify_entities",
        input_manifest={"semantic_inputs": {"sample": {"corrected_version_id": str(corrected)}}},
    )
    index = SimpleNamespace(
        kind="live.partial_report.index",
        input_manifest={"semantic_inputs": {"version_id": str(report)}},
    )
    assert _auxiliary_input_version_ids(entity) == [corrected]
    assert _auxiliary_input_version_ids(index) == [report]


def test_partial_report_coverage_summary_uses_frozen_numbers() -> None:
    assert (
        _coverage_summary(
            {"duration_ms": 3000, "transcribed_bps": 3333, "corrected_bps": 0, "gaps": [{}]}
        )
        == "转录覆盖 33.33%；校对覆盖 0.00%；存在 1 条缺失记录"
    )
    assert _coverage_summary({"duration_ms": None, "gaps": []}) == ("总时长未知")
