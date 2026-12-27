"""M1-07 发布回执、重算和恢复不依赖材料诊断或新旧成功枚举。"""

import asyncio
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import DocumentVersion, Task
from finintel.timeline import manual
from finintel.timeline.summary_tasks import WORKFLOW
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE
from finintel.timeline.transcript_final import ReplayReport
from test_coverage import gap, line, measure


def _publication(state: str, stage: str) -> tuple[Task, DocumentVersion, ReplayReport, Task]:
    source, version, base = uuid4(), uuid4(), uuid4()
    text = line(0, 1000, corrected=True)
    coverage = measure([(0, 1000)], [text], [gap(1000, 1500)], extent=1500)
    refs = [str(text.anchor_id)]
    page: dict[str, Any] = {
        "title": "分章",
        "brief": "摘要",
        "brief_anchor_refs": refs,
        "sections": [{"heading": "专题", "text": "内容", "anchor_refs": refs}],
        "limitations": [],
    }
    report = ReplayReport(
        input_hash="same-input",
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        coverage_notes=(),
        report={**page, "limitations": [LOCAL_ASSEMBLY_NOTE]},
        limitations=(LOCAL_ASSEMBLY_NOTE,),
    )
    spec = {
        "session_id": str(coverage.session_id),
        "code": "PT-010",
        "digest": report.input_hash,
        "base": str(base),
    }
    chapter = Task(
        id=uuid4(),
        state=state,
        kind="live.summary",
        content_id=coverage.content_id,
        input_manifest={"semantic_inputs": {**spec, "summary_stage": "chapters"}},
        result_manifest={
            "chapters": [page],
            "workflows": {
                WORKFLOW: {
                    "steps": {
                        "chapter_page:0": {
                            "digest": report.input_hash,
                            "output": page,
                            "run_id": str(uuid4()),
                        }
                    },
                    "inflight": [],
                }
            },
        },
    )
    publisher = Task(
        id=uuid4(),
        state=state,
        kind="live.summary",
        content_id=coverage.content_id,
        input_manifest={
            "external_side_effects": False,
            "semantic_inputs": {
                **spec,
                "summary_stage": stage,
                "recovered_from_task_id": str(source),
            },
        },
        result_manifest={"result_version_ids": [str(version)], "source_task_id": str(source)},
    )
    head = DocumentVersion(
        id=version,
        parent_version_id=base,
        origin="ai",
        input_hash=report.input_hash,
        payload={
            **report.model_dump(mode="json"),
            "task_id": str(publisher.id),
            "simulated": False,
        },
    )
    return publisher, head, report, chapter


@pytest.mark.parametrize("state", ["SUCCESS", "PARTIAL_SUCCESS"])
@pytest.mark.parametrize("stage", ["overview", "detail"])
def test_manual_reuse_requires_local_publication_receipt(state: str, stage: str) -> None:
    publisher, head, report, chapter = _publication(state, stage)
    db = AsyncMock()
    db.scalars.return_value = [chapter]
    assert asyncio.run(manual.published_chapters(db, head, publisher, report)) is chapter
    assert publisher.state == state
    assert report.coverage.partial
    assert not db.execute.called


@pytest.mark.parametrize(
    "bad",
    [
        "state",
        "base",
        "version",
        "owner",
        "source",
        "self",
        "incomplete",
        "simulated",
        "paid",
        "no_note",
        "wrong_run",
        "missing_page",
    ],
)
def test_success_label_alone_is_not_a_regeneration_receipt(bad: str) -> None:
    publisher, head, report, chapter = _publication("SUCCESS", "detail")
    db = AsyncMock()
    db.scalars.return_value = [chapter]
    if bad == "state":
        publisher.state = "RUNNING"
    elif bad == "base":
        head.parent_version_id = uuid4()
    elif bad == "version":
        publisher.result_manifest["result_version_ids"] = [str(uuid4())]
    elif bad == "owner":
        head.payload["task_id"] = str(uuid4())
    elif bad == "source":
        publisher.result_manifest["source_task_id"] = str(uuid4())
    elif bad == "self":
        publisher.input_manifest["semantic_inputs"]["recovered_from_task_id"] = str(publisher.id)
        publisher.result_manifest["source_task_id"] = str(publisher.id)
    elif bad == "incomplete":
        publisher.result_manifest["next_request"] = "detail:1"
    elif bad == "simulated":
        head.payload["simulated"] = True
    elif bad == "paid":
        publisher.input_manifest["external_side_effects"] = True
    elif bad == "no_note":
        report = report.model_copy(update={"limitations": ()})
    elif bad == "wrong_run":
        head.agent_run_id = uuid4()
    elif bad == "missing_page":
        chapter.result_manifest["workflows"][WORKFLOW]["steps"] = {}
    with pytest.raises(ValueError, match=r"来源|发布凭据|检查点"):
        asyncio.run(manual.published_chapters(db, head, publisher, report))


def test_recovered_publication_must_be_linked_and_reconciled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publisher, _, report, chapter = _publication("SUCCESS", "overview")
    spec = dict(publisher.input_manifest["semantic_inputs"])
    spec.pop("recovered_from_task_id")
    held = Task(
        id=uuid4(),
        kind="live.summary",
        content_id=publisher.content_id,
        state="RETRY_WAITING",
        control="none",
        control_reason="unknown_external_side_effect",
        idempotency_key="older",
        input_manifest={"semantic_inputs": spec},
        result_manifest={},
    )
    db = AsyncMock()
    db.scalars.return_value = [held]
    db.scalar.return_value = publisher.id
    receipts = AsyncMock(return_value=(set(), set()))
    monkeypatch.setattr(manual, "settled_failures", receipts)
    assert not asyncio.run(manual.only_recovered_holds(db, chapter, report))
    dialect: type[Dialect] = postgresql.dialect
    query = db.scalar.await_args.args[0].compile(dialect=dialect())
    assert ["SUCCESS", "PARTIAL_SUCCESS"] in query.params.values()
    assert "jsonb_build_array" in str(query)
    assert "report_key" in str(query)
    receipts.return_value = (set(), {held.idempotency_key})
    assert asyncio.run(manual.only_recovered_holds(db, chapter, report))
    db.scalar.return_value = None
    assert not asyncio.run(manual.only_recovered_holds(db, chapter, report))
