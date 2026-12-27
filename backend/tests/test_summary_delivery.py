"""M1-07 发布回执、重算和恢复不依赖材料诊断或新旧成功枚举。"""

import asyncio
from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.ai.errors import SemanticValidationError
from finintel.ai.prompts import PromptCompiler
from finintel.db.models import Document, DocumentVersion, Task
from finintel.runtime.events import DomainEventWriter
from finintel.timeline import final_store, manual
from finintel.timeline.hierarchy import next_transcript_node
from finintel.timeline.summary_tasks import WORKFLOW
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, published_summary, summary_view
from finintel.timeline.transcript_final import FrozenInput, ReplayReport
from finintel.timeline.whole_session import WholeSessionRunner, _Step
from test_ai_prompts import resources, snapshot
from test_ai_strict_validation import validator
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


@pytest.mark.parametrize("local", [False, True])
def test_publish_and_read_preserve_frozen_diagnostics(
    monkeypatch: pytest.MonkeyPatch, local: bool
) -> None:
    publisher, _, report, _ = _publication("SUCCESS", "detail")
    legacy = "部分完成，缺失范围见冻结覆盖清单。"
    notes = (legacy, LOCAL_ASSEMBLY_NOTE) if local else (legacy,)
    report = report.model_copy(
        update={"limitations": notes, "report": {**report.report, "limitations": list(notes)}}
    )
    db = MagicMock()
    db.flush = AsyncMock()
    saved: list[DocumentVersion] = []

    def add(row: object) -> None:
        if isinstance(row, (Document, DocumentVersion)):
            row.id = uuid4()
        if isinstance(row, DocumentVersion):
            saved.append(row)

    db.add.side_effect = add
    monkeypatch.setattr(final_store, "ready_coverage", AsyncMock(return_value=report.coverage))
    monkeypatch.setattr(final_store, "current", AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(DomainEventWriter, "append", AsyncMock())
    run = None if local else uuid4()
    receipt = asyncio.run(final_store.publish_report(db, report, None, publisher.id, run))
    (version,) = saved
    assert receipt == {"result_version_ids": [str(version.id)], "partial": True}
    assert version.agent_run_id == run
    assert version.input_hash == report.input_hash
    assert legacy not in version.body
    view = published_summary(version.payload)
    assert view.task_id == publisher.id
    assert view.transcribed_bps == report.coverage.transcribed_bps
    assert view.gaps == report.coverage.gaps
    assert view.citations == report.coverage.lines
    assert (LOCAL_ASSEMBLY_NOTE in view.limitations) is local
    assert view.partial
    # 历史读取只调整固定说明，冻结版本、摘要、引用和原始内容不能改写。
    historic = deepcopy(version.payload)
    historic["view"]["limitations"] = list(notes)
    before = deepcopy(historic)
    assert published_summary(historic) == view
    assert historic == before
    historic["view"]["citations"][0]["text"] = "不属于该版本的原文"
    with pytest.raises(ValueError, match="冻结逐字稿"):
        published_summary(historic)
    historic["view"]["sections"] = []
    with pytest.raises(ValueError, match="正文"):
        published_summary(historic)


def _legacy_report() -> dict[str, Any]:
    _, head, report, _ = _publication("PARTIAL_SUCCESS", "detail")
    view = summary_view(
        report, session_id=report.coverage.session_id, content_id=report.coverage.content_id
    )
    # 初版报告没有 projection，历史覆盖快照也没有无语音时长。
    payload = head.payload
    payload["coverage"].pop("no_speech_ms")
    payload["partial"] = view.partial
    payload["view"] = {**view.model_dump(mode="json"), "simulated": False}
    return payload


def test_legacy_report_and_compact_projection_keep_readable_body() -> None:
    payload = _legacy_report()
    view = published_summary(payload)
    assert view.sections[0].text == "内容"
    compact = {"view": payload["view"], "task_id": payload["task_id"]}
    assert published_summary(compact) == view
    compact["view"]["sections"] = []
    with pytest.raises(ValueError, match="正文"):
        published_summary(compact)


@pytest.mark.parametrize("damage", ["empty", "missing", "null", "invalid", "lines", "gaps", "bps"])
def test_damaged_report_cannot_be_read_as_compact_projection(damage: str) -> None:
    payload = _legacy_report()
    if damage in ("empty", "missing"):
        del payload["coverage"]
        if damage == "empty":
            payload["view"]["sections"] = []
    elif damage == "null":
        payload["coverage"] = None
    elif damage == "invalid":
        payload["coverage"] = {}
    elif damage == "lines":
        payload["coverage"]["lines"] = []
    elif damage == "gaps":
        payload["coverage"]["gaps"] = []
    elif damage == "bps":
        payload["coverage"]["transcribed_bps"] = 10000
    with pytest.raises(ValueError, match=r"正文|Coverage|冻结逐字稿"):
        published_summary(payload)


@pytest.mark.parametrize(
    "bad", ["coverage", "base", "brief", "empty", "foreign", "source", "numbers"]
)
def test_unusable_report_is_not_written(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    publisher, head, report, _ = _publication("SUCCESS", "overview")
    coverage = report.coverage
    if bad == "coverage":
        coverage = coverage.model_copy(update={"content_id": uuid4()})
    elif bad == "brief":
        report.report["brief"] = "  "
    elif bad == "empty":
        report.report["sections"] = []
    elif bad == "foreign":
        report.report["sections"][0]["anchor_refs"] = [str(uuid4())]
    elif bad == "source":
        report.report["limitations"] = []
    elif bad == "numbers":
        report.report["sections"][0]["text"] = "未经原文证实的100元。"
    db = MagicMock()
    current = (None, head if bad == "base" else None)
    monkeypatch.setattr(final_store, "ready_coverage", AsyncMock(return_value=coverage))
    monkeypatch.setattr(final_store, "current", AsyncMock(return_value=current))
    with pytest.raises(ValueError, match=r"覆盖|基线|正文|引用|来源"):
        asyncio.run(final_store.publish_report(db, report, None, publisher.id, None))
    db.add.assert_not_called()


@pytest.mark.parametrize("phase", ["page", "overview", "detail"])
def test_legacy_resume_revalidates_saved_output_without_sending(phase: str) -> None:
    _, _, report, _ = _publication("SUCCESS", "detail")
    coverage = report.coverage
    handler = MagicMock()
    handler.stack.runtime.compiler = PromptCompiler(resources())
    handler.stack.validator = validator()
    handler.stack.runtime.run = AsyncMock()
    ctx = MagicMock()
    ctx.runtime.begin_workflow_step = AsyncMock()
    runner = WholeSessionRunner(handler, ctx, {"session_id": str(coverage.session_id)})
    runner.content = coverage.content_id
    runner.frozen = FrozenInput(coverage, snapshot("PT-004"), snapshot("PT-010"), report.input_hash)
    root = next_transcript_node(coverage, ())
    refs = [str(coverage.lines[0].anchor_id)]

    def output(headings: list[str]) -> dict[str, Any]:
        return {
            "title": "风险与交易条件",
            "brief": "主要讨论交易条件",
            "brief_anchor_refs": refs,
            "brief_evidence_refs": [],
            "limitations": [],
            "sections": [
                {
                    "heading": heading,
                    "kind": "creator_statement",
                    "text": f"原文谈到{heading}",
                    "anchor_refs": refs,
                    "evidence_refs": [],
                }
                for heading in headings
            ],
        }

    overview = output(["结论｜风险", "专题｜条件"])
    detail = output(["详述｜风险｜约束"])
    page = output(["分章"])
    invalid = {"page": page, "overview": overview, "detail": detail}[phase]
    invalid["sections"][0]["anchor_refs"] = [str(uuid4())]
    runner.steps = {
        "summary.page.0": _Step(page, str(uuid4())),
        "summary.edition.综述": _Step(overview, str(uuid4())),
        "summary.edition.详述": _Step(detail, str(uuid4())),
    }
    resume = runner._summary_page(0, root) if phase == "page" else runner._editions(root, ())
    with pytest.raises(SemanticValidationError, match="unknown_ref"):
        asyncio.run(resume)
    invalid["sections"][0]["anchor_refs"] = refs
    valid = runner._summary_page(0, root) if phase == "page" else runner._editions(root, ())
    restored = asyncio.run(valid)
    assert restored.output["sections"] == (
        page["sections"] if phase == "page" else overview["sections"] + detail["sections"]
    )
    ctx.runtime.begin_workflow_step.assert_not_awaited()
    handler.stack.runtime.run.assert_not_awaited()
