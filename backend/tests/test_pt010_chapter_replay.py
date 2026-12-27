"""ADR-311 前后的 all-v1 短引用分章应按各自登记的导航精确回放。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.prompt_governance import PROMPT_OWNED_RULES
from finintel.ai.resources import canonical_sha256
from finintel.ai.validation import SemanticContext
from finintel.timeline import review
from finintel.timeline.edition import compact_envelope
from finintel.timeline.summary_tasks import chapter_page, pack_pages
from finintel.timeline.transcript_final import NO_TOOLS, analysis_envelope
from test_ai_strict_validation import validator
from test_analysis_round_policy import pilot
from test_summary_stage_recovery import _chapter, _fixture


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("middle_page", [False, True])
def test_full_page_replay_checks_stored_navigation_and_still_demands_all_refs(
    legacy: bool, middle_page: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(5 if middle_page else 3)
    coverage, snap = frozen.coverage, frozen.summary
    snap.task.variables = {"business_rules_source": PROMPT_OWNED_RULES}
    if middle_page:
        # 前后页的短编号也从 s1 起。历史运行只能选择中间页自己的版本和锚点。
        left, first, second, third, right = coverage.lines
        outer = {"raw_text": "原" * 20_000, "text": "稿" * 20_000}
        lines = (
            left.model_copy(update=outer),
            first.model_copy(update={"text": "中" * 20_001}),
            second,
            third,
            right.model_copy(update=outer),
        )
        coverage = coverage.model_copy(update={"lines": lines})
        assert pack_pages(coverage, 16384) == [lines[:1], lines[1:4], lines[4:]]
    page = chapter_page(coverage, coverage.lines[1:4] if middle_page else coverage.lines)
    envelope = compact_envelope(analysis_envelope(snap, coverage, page.lines, page.payload))
    refs = [str(line.anchor_id) for line in page.lines]
    short = ["s1", "s2", "s3"]
    if legacy:
        # 旧运行也有 all-v1，发送时只登记一条整页导航，不能套用现在的逐行导航。
        timeline = [{"heading": "最终逐字稿窗口", "anchor_refs": short}]
        stored = [{"heading": "最终逐字稿窗口", "anchor_refs": refs}]
    else:
        timeline = [{"heading": f"原文 {i}", "anchor_refs": [r]} for i, r in enumerate(short, 1)]
        stored = [{"heading": f"原文 {i}", "anchor_refs": [r]} for i, r in enumerate(refs, 1)]
        assert envelope.payload["timeline"] == timeline
    expected = envelope.model_copy(update={"payload": {**envelope.payload, "timeline": timeline}})
    versions = sorted(
        str(v) for line in page.lines for v in (line.raw_version_id, line.corrected_version_id) if v
    )
    payload = {
        k: v for k, v in envelope.payload.items() if k not in ("coverage", "final_transcript")
    }
    payload["timeline"] = stored
    run = SimpleNamespace(
        model_snapshot={"provider": "deepseek", "request_profile": "chapter_page"},
        input_manifest={
            "analysis_payload": payload,
            "final_transcript_version": "adopted-v1",
            "as_of": envelope.as_of.isoformat(),
            "input_version_ids": versions,
            "prompt_version_ids": [str(v.id) for v in snap.versions],
            "envelope_hash": canonical_sha256(expected.model_dump(mode="json")),
        },
    )
    task = SimpleNamespace(
        content_id=coverage.content_id,
        input_manifest={
            "runtime_handler": "live.analysis",
            "semantic_inputs": {"session_id": str(coverage.session_id), "code": "PT-010"},
        },
    )
    service = MagicMock()
    service.prompts.historical_snapshot = AsyncMock(return_value=snap)
    live = SimpleNamespace(
        content_id=coverage.content_id, state="CLOSED", ended_at=coverage.ended_at
    )
    service.database.session.return_value.__aenter__.return_value.get = AsyncMock(return_value=live)
    monkeypatch.setattr(review, "source_task", AsyncMock(return_value=(run, task)))
    monkeypatch.setattr(review, "eligible", AsyncMock(return_value=coverage.content_id))
    monkeypatch.setattr(review, "ready_coverage", AsyncMock(return_value=coverage))
    spec = MagicMock(content_id=coverage.content_id)
    spec.request = MagicMock(task_code="PT-010", source_run_id=uuid4(), review_model="flash")
    access = pilot(coverage.session_id)
    replay = asyncio.run(review.analysis_request(service, spec, access))
    assert replay.envelope == expected
    assert replay.extra_metadata["request_profile"] == "chapter_page"
    with pytest.raises(SemanticValidationError, match=r"uncited_chapter_anchors.*s2, s3"):
        validator().semantic(
            "PT-010",
            _chapter(["s1"]),
            SemanticContext(replay.envelope, None, NO_TOOLS),
            schema_path="report",
        )
    # 导航被删或顺序变化后，不能依靠当前锚点重建并误通过原摘要。
    reordered = (
        [{"heading": "最终逐字稿窗口", "anchor_refs": refs[::-1]}] if legacy else stored[::-1]
    )
    for invalid in ([], reordered):
        payload["timeline"] = invalid
        with pytest.raises(ValueError, match="无法精确重建历史输入"):
            asyncio.run(review.analysis_request(service, spec, access))
