"""提示词发布证据仅用内存合成数据，覆盖历史标志与实际校验结论冲突。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from finintel.ai import prompt_admin as admin
from finintel.ai.prompt_review import REAL_KINDS, REVIEW_KIND
from finintel.runtime.states import TaskState


def evidence(monkeypatch: pytest.MonkeyPatch, code: str = "PT-020") -> SimpleNamespace:
    paid = code in REAL_KINDS
    ids = [str(uuid4()) for _ in range(3)]
    samples = [str(uuid4())]
    candidate = MagicMock(id=uuid4())
    template = MagicMock(id=uuid4(), code=code, layer="task")
    mode = "provider" if paid else "replay"
    output: dict[str, object] = {"sections": [], "limitations": [], "followups": []}
    request = {
        "mode": mode,
        "task_code": code,
        "baseline_version_id": ids[-1],
        "candidate_version_id": str(candidate.id),
        **(
            {"source_run_id": str(uuid4()), "max_cost_cny": "1"}
            if paid
            else {
                "envelope": {
                    "task_code": code,
                    "mode": "knowledge",
                    "payload": {},
                    "as_of": datetime.now(UTC).isoformat(),
                    "knowledge_cutoff": None,
                },
                "sample_version_ids": samples,
                "model_label": "fixture",
                "baseline_output": output,
                "candidate_output": output,
            }
        ),
    }
    spec = {
        "template_id": str(template.id),
        "baseline_ids": ids,
        "candidate_ids": [*ids[:2], str(candidate.id)],
        "baseline_hashes": ["g", "f", "base"],
        "candidate_hashes": ["g", "f", "draft"],
        "request": request,
    }
    side = {
        "model": "fixture",
        "elapsed_ms": 1,
        "output": output,
        "valid": True,
        "cost_unknown": False,
    }
    report: dict[str, Any] = {
        "task_code": code,
        "mode": mode,
        "safe_to_review": True,
        "sample_version_ids": samples,
        "baseline": dict(side),
        "candidate": dict(side),
    }
    task = MagicMock(
        id=uuid4(),
        kind=REAL_KINDS.get(code, REVIEW_KIND),
        state=TaskState.SUCCESS,
        input_manifest={"semantic_inputs": spec},
        result_manifest={"prompt_review": report},
        created_at=datetime.now(UTC),
        control_reason=None,
    )
    active = MagicMock(versions=[MagicMock(id=UUID(i)) for i in ids])
    active.template.integration = "pilot" if paid else "offline"
    monkeypatch.setattr(admin, "current_snapshot", AsyncMock(return_value=active))
    monkeypatch.setattr(admin, "frozen_snapshots", AsyncMock(return_value=(active, active)))
    db = MagicMock()
    config = MagicMock(id=uuid4(), active=True, config={"config_version": "1"})
    records = {task.id: task, config.id: config}
    attempt = uuid4()
    receipts = []
    runs = []
    if paid:
        for label in ("baseline", "candidate"):
            run = MagicMock(
                id=uuid4(),
                state="VALIDATED",
                task_attempt_id=attempt,
                agent_kind=code,
                provider_config_id=config.id,
                model_snapshot={
                    "provider": "deepseek",
                    "model_id": "fixture",
                    "config_version": "1",
                },
                input_manifest={
                    "envelope_hash": "same",
                    "input_version_ids": samples,
                    "prompt_version_ids": spec[label + "_ids"],
                },
            )
            records[run.id] = run
            report[label].update(agent_run_id=str(run.id), cost_cny="0.001")
            runs.append(run)
            receipts.append((run.id, uuid4(), Decimal("0.001")))
    db.get = AsyncMock(side_effect=lambda _, key: records.get(key))
    db.scalar = AsyncMock(return_value=task.id)
    db.execute = AsyncMock(return_value=receipts)
    body = admin.ReleaseWrite(
        expected_published_version_id=active.versions[-1].id,
        test_task_ids=(task.id,),
        review_note="合成核验",
    )
    return SimpleNamespace(
        task=task,
        report=report,
        runs=runs,
        receipts=receipts,
        args=(db, MagicMock(), template, candidate, body),
    )


def reject(case: SimpleNamespace) -> None:
    with pytest.raises(HTTPException) as error:
        asyncio.run(admin.check_release_evidence(*case.args))
    assert error.value.status_code == 409


@pytest.mark.parametrize("label", ["baseline", "candidate"])
@pytest.mark.parametrize(
    "change",
    [
        {"valid": False},
        {"valid": "true"},
        {"output": {}},
        {"output": None},
        {"output": {"other": "非本次输入"}},
        {"reason": "拒答"},
        {"cost_unknown": True},
        {"model": "other"},
    ],
)
def test_conflicting_side_never_qualifies(
    monkeypatch: pytest.MonkeyPatch, label: str, change: dict[str, object]
) -> None:
    case = evidence(monkeypatch)
    case.report[label].update(change)
    reject(case)
    result = admin.review_view(case.task).result
    assert result is None or not result.safe_to_review
    assert case.report["safe_to_review"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"safe_to_review": False},
        {"safe_to_review": "true"},
        {"sample_version_ids": []},
        {"sample_version_ids": [str(uuid4())]},
        {"task_code": "PT-001"},
    ],
)
def test_unverified_report_never_qualifies(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    case = evidence(monkeypatch)
    case.report.update(change)
    reject(case)


@pytest.mark.parametrize("report", [None, {}, {"candidate": "缺少其余字段"}])
def test_broken_report_rejected_without_server_error(
    monkeypatch: pytest.MonkeyPatch, report: object
) -> None:
    case = evidence(monkeypatch)
    case.task.result_manifest["prompt_review"] = report
    reject(case)
    assert admin.review_view(case.task).result is None


@pytest.mark.parametrize("code", ["PT-020", *REAL_KINDS])
def test_consistent_evidence_accepted(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    case = evidence(monkeypatch, code)
    asyncio.run(admin.check_release_evidence(*case.args))
    report = admin.review_view(case.task).result
    assert report is not None
    assert report.safe_to_review


def test_unrelated_candidate_snapshot_never_qualifies(monkeypatch: pytest.MonkeyPatch) -> None:
    case = evidence(monkeypatch)
    case.task.input_manifest["semantic_inputs"]["candidate_ids"][2] = str(uuid4())
    reject(case)
    report = admin.review_view(case.task).result
    assert report is not None
    assert not report.safe_to_review


def test_paid_refusal_preserved_but_not_eligible(monkeypatch: pytest.MonkeyPatch) -> None:
    case = evidence(monkeypatch, "PT-026")
    case.report["candidate"].update(valid=False, output=None, reason="证据不足")
    reject(case)
    view = admin.review_view(case.task)
    assert view.state == TaskState.SUCCESS
    assert view.result is not None
    assert view.result.candidate.reason == "证据不足"
    assert not view.result.safe_to_review


@pytest.mark.parametrize("code", list(REAL_KINDS))
def test_cross_attempt_never_qualifies(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    case = evidence(monkeypatch, code)
    case.runs[1].task_attempt_id = uuid4()
    reject(case)


@pytest.mark.parametrize(
    "defect", ["missing", "unsettled", "repeated", "wrong_amount", "not_finite", "same_run"]
)
def test_unverified_receipt_never_qualifies(monkeypatch: pytest.MonkeyPatch, defect: str) -> None:
    case = evidence(monkeypatch, "PT-025")
    if defect == "missing":
        case.receipts.pop()
    elif defect == "unsettled":
        case.receipts.append((case.runs[1].id, uuid4(), None))
    elif defect == "repeated":
        case.receipts.append(case.receipts[1])
        case.report["candidate"]["cost_cny"] = "0.002"
    elif defect == "same_run":
        case.report["candidate"]["agent_run_id"] = case.report["baseline"]["agent_run_id"]
    else:
        case.report["candidate"]["cost_cny"] = "NaN" if defect == "not_finite" else "0.002"
    reject(case)
