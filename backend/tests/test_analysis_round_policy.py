"""直播分析请求必须把一次结构化修复资格传到模型运行时。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from finintel.ai.models import AgentLimits, AgentRequest, ApprovalSet, RunMode
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import AIResources
from finintel.ai.scene_routing import MAX_ROUTE_OUTPUT_TOKENS
from finintel.config.models import AnalysisPilot
from finintel.db.models import PromptVersion
from finintel.runtime.service import TaskDraft
from finintel.timeline.analysis import Plan
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.hierarchy import SummaryNode
from finintel.timeline.transcript_final import (
    WORKFLOW,
    FrozenInput,
    transcript_page_payload,
)

ROOT = Path(__file__).resolve().parents[2]


def snapshot(code: str) -> PromptSnapshot:
    resources = AIResources(ROOT)
    spec = resources.manifest.template(code)
    layers = {
        "global": resources.path("prompts/layers/global.md").read_text(encoding="utf-8"),
        "finance": resources.path("prompts/layers/finance.md").read_text(encoding="utf-8"),
    }

    def version(
        template_id: uuid.UUID, body: str, schema: dict[str, object] | None
    ) -> PromptVersion:
        return PromptVersion(
            id=uuid.uuid4(),
            template_id=template_id,
            revision=1,
            body=body,
            variables={},
            output_schema=schema or {},
            state="published",
        )

    return PromptSnapshot(
        task=version(
            uuid.uuid4(),
            resources.path(spec.path).read_text(encoding="utf-8"),
            resources.schema(spec.output_schema),
        ),
        global_layer=version(uuid.uuid4(), layers["global"], None),
        finance_layer=version(uuid.uuid4(), layers["finance"], None),
        template=spec,
    )


def draft(code: str) -> TaskDraft:
    return TaskDraft(
        kind="live.summary" if code != "PT-003" else "live.topics",
        queue="batch_analysis" if code != "PT-003" else "realtime_analysis",
        workflow_key=WORKFLOW if code != "PT-003" else "live_timeline",
        workflow_version="1",
        scope_key=str(uuid.uuid4()),
        node_id=code,
        semantic_inputs={"code": code},
        config_signature="fixture",
        external_side_effects=True,
    )


def pilot(session_id: uuid.UUID) -> AnalysisPilot:
    return AnalysisPilot(session_id=session_id, limit_cny=Decimal("1"), max_calls=10)


def frozen(code: str) -> tuple[FrozenInput, uuid.UUID]:
    now = datetime.now(UTC)
    session_id, content_id = uuid.uuid4(), uuid.uuid4()
    line = Line(
        anchor_id=uuid.uuid4(),
        raw_version_id=uuid.uuid4(),
        corrected_version_id=None,
        start_ms=0,
        end_ms=30_000,
        precision="PTS",
        raw_text="第一段原文。",
        text="第一段原文。",
    )
    coverage = Coverage(
        session_id=session_id,
        content_id=content_id,
        ended_at=now,
        sealed_at=now,
        duration_ms=30_000,
        audio_ms=30_000,
        transcribed_ms=30_000,
        corrected_ms=30_000,
        audio_bps=8000,
        transcribed_bps=8000,
        corrected_bps=8000,
        partial=False,
        gaps=(),
        lines=(line,),
    )
    rebuild = snapshot(code)
    return FrozenInput(coverage, rebuild, snapshot("PT-010"), "fixture"), content_id


def test_final_timeline_request_keeps_one_repair_round() -> None:
    frozen_input, content_id = frozen("PT-004")
    plan = Plan(
        draft("PT-004"),
        frozen_input.rebuild,
        content_id,
        frozen=frozen_input,
    )
    request = asyncio.run(
        plan.request(MagicMock(), MagicMock(), pilot(frozen_input.coverage.session_id))
    )

    assert request.limits.max_rounds == 2
    assert request.limits.max_total_tokens == 108_000
    assert request.limits.max_output_tokens == 4000


def test_summary_request_uses_provider_maximum_output_and_two_round_budget() -> None:
    frozen_input, content_id = frozen("PT-010")
    coverage = frozen_input.coverage
    plan = Plan(
        draft("PT-010"),
        frozen_input.summary,
        content_id,
        frozen=frozen_input,
        node=SummaryNode(
            coverage.lines,
            transcript_page_payload(coverage, coverage.lines),
            True,
        ),
    )

    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))

    assert request.limits.max_rounds == 2
    assert request.limits.max_output_tokens == MAX_ROUTE_OUTPUT_TOKENS == 393216
    assert request.limits.max_total_tokens == 2 * (46000 + MAX_ROUTE_OUTPUT_TOKENS) == 878432


def test_realtime_timeline_request_does_not_drop_prepared_repair_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finintel.ai.models import PromptEnvelope

    approvals = ApprovalSet(
        task_allowed_tools=frozenset(),
        user_authorized_tools=frozenset(),
        provider_capabilities=frozenset(),
    )
    envelope = PromptEnvelope(
        task_code="PT-003",
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={},
    )
    prepared = AgentRequest(
        task_code="PT-003",
        model_role="fast",
        mode=RunMode.PIPELINE,
        envelope=envelope,
        limits=AgentLimits(max_rounds=2),
        approvals=approvals,
    )

    async def prepare(*args: object, **kwargs: object) -> AgentRequest:
        return prepared

    monkeypatch.setattr("finintel.timeline.analysis.prepare", prepare)
    session_id = uuid.uuid4()
    plan = Plan(draft("PT-003"), snapshot("PT-003"), uuid.uuid4(), batch=MagicMock())
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(session_id)))

    assert request.limits.max_rounds == 2
    assert request.model_role == "live_analysis"
