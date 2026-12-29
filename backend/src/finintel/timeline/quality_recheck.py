"""ADR-331。已结账的语义误拒只复核被完整保存的原答，不请求模型。"""

from dataclasses import replace
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentRequest, PromptRequestSnapshot
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime, _initial_messages, _parse_decision
from finintel.ai.validation import SemanticContext
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.quality_batch import BATCH_ID, CONTENT_BY_SESSION, validate_batch
from finintel.runtime.service import TaskDraft

from .window_review import decode_window

SOURCE = "recheck_window"


def reviewable(task: Task) -> bool:
    failure = task.result_manifest.get("failure", {})
    return (
        task.state == "FAILED"
        and task.control_reason == "ANALYSIS_FAILED"
        and failure.get("reason") == "MODEL_SEMANTIC"
        and failure.get("side_effect_state") == "confirmed"
        and not task.result_manifest.get("result_version_ids")
        and task.input_manifest.get("external_side_effects") is True
        and SOURCE not in task.input_manifest["semantic_inputs"]
    )


def recheck_draft(original: TaskDraft, failed: Task) -> TaskDraft:
    if (
        not reviewable(failed)
        or not original.external_side_effects
        or original.kind != "live.topics"
        or original.content_id != failed.content_id
        or original.idempotency_key() != failed.idempotency_key
        or any(failed.input_manifest.get(k) != v for k, v in original.manifest().items())
    ):
        raise ValueError("无法绑定已结算的时间轴原任务")
    return replace(
        original,
        external_side_effects=False,
        semantic_inputs={**original.semantic_inputs, SOURCE: str(failed.id)},
    )


def original_answer(
    run: AgentRun, rows: list[tuple[UsageReservation, UsageLedger | None]]
) -> tuple[str, str]:
    if len(rows) != 2:
        raise ValueError("缺少唯一的原答与修复账本")
    for i, (reserve, ledger) in enumerate(rows, 1):
        if (
            reserve.agent_run_id != run.id
            or reserve.request_key != f"{run.id}:chat:{i}"
            or reserve.state != "settled"
            or not ledger
            or ledger.reservation_id != reserve.id
            or ledger.quality != "reported"
            or ledger.budget_currency != "CNY"
            or ledger.budget_amount < 0
            or ledger.usage.get("real_supplier_spend") is not True
            or ledger.usage.get("simulated") is not False
            or ledger.usage.get("model_version") != "deepseek-flash"
            or ledger.usage.get("finish_reason") != "stop"
        ):
            raise ValueError("原答或修复费用未确认")
    first, bill = rows[0]
    assert bill
    source = PromptRequestSnapshot.model_validate(first.prompt_snapshot)
    repair = PromptRequestSnapshot.model_validate(rows[1][0].prompt_snapshot)
    for snapshot in (source, repair):
        if canonical_sha256(snapshot.model_dump(mode="json")["messages"]) != snapshot.messages_hash:
            raise ValueError("窗口消息摘要不匹配")
    if (
        len(source.messages) != 3
        or repair.messages[:3] != source.messages
        or [m.role for m in repair.messages[3:]] != ["assistant", "system"]
    ):
        raise ValueError("修复消息缺少原答")
    raw = repair.messages[3].content
    digest = sha256(raw.encode()).hexdigest()
    if digest != bill.usage.get("response_sha256") or len(raw.encode()) != bill.usage.get(
        "response_bytes"
    ):
        raise ValueError("原答截断或摘要不匹配")
    return raw, digest


async def revalidate(
    db: AsyncSession,
    runtime: AgentRuntime,
    snapshot: PromptSnapshot,
    request: AgentRequest,
    task: Task,
) -> tuple[dict[str, Any], UUID, dict[str, Any]]:
    m = task.input_manifest
    scope = m["quality_batch"]
    sid = validate_batch(scope)
    spec = m["semantic_inputs"]
    source = await db.get(Task, UUID(spec[SOURCE]))
    if (
        task.kind != "live.topics"
        or request.task_code != "PT-003"
        or scope["batch_id"] != BATCH_ID
        or spec["quality_batch"] != scope
        or task.content_id != CONTENT_BY_SESSION[sid]
        or m["external_side_effects"] is not False
        or not source
        or not reviewable(source)
        or source.kind != task.kind
        or source.content_id != task.content_id
        or source.input_manifest["semantic_inputs"]
        != {k: v for k, v in spec.items() if k != SOURCE}
        or any(
            source.input_manifest[k] != m[k]
            for k in ("quality_batch", "topic_window_hash", "chat_policy")
        )
    ):
        raise ValueError("时间轴复核输入或授权已变化")
    runs = list(
        await db.scalars(
            select(AgentRun)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(TaskAttempt.task_id == source.id)
        )
    )
    if len(runs) != 1:
        raise ValueError("缺少唯一模型运行")
    run = runs[0]
    saved = run.input_manifest
    if (
        run.state != "FAILED"
        or run.agent_kind != "PT-003"
        or run.model_snapshot.get("model_id") != "deepseek-flash"
        or run.model_snapshot.get("provider") != "deepseek"
        or saved["prompt_version_ids"] != scope["prompt_ids"]
        or saved["input_version_ids"] != list(map(str, request.input_version_ids))
    ):
        raise ValueError("时间轴复核运行不一致")
    rows = (
        await db.execute(
            select(UsageReservation, UsageLedger)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(UsageReservation.agent_run_id == run.id)
            .order_by(UsageReservation.request_key)
        )
    ).all()
    raw, digest = original_answer(run, [(r, ledger) for r, ledger in rows])
    first = rows[0][0].prompt_snapshot
    env = decode_window(first, saved["envelope_hash"])
    if env != request.envelope.model_copy(update={"as_of": env.as_of}):
        raise ValueError("时间轴原文、采用稿或缺口变更")
    compiled = runtime.compiler.compile(snapshot, env)
    if (
        tuple(_initial_messages(compiled)) != PromptRequestSnapshot.model_validate(first).messages
        or list(map(str, compiled.prompt_version_ids)) != scope["prompt_ids"]
        or saved["schema_hash"] != compiled.schema_hash
        or saved["host_safety_hash"] != compiled.host_safety_hash
        or saved["prompt_hashes"] != list(compiled.prompt_hashes)
    ):
        raise ValueError("时间轴提示词或契约变更")
    answer = _parse_decision(raw)
    if answer.decision != "final" or not answer.output:
        raise ValueError("没有完整终稿")
    output = runtime.validator.validate_output(answer.output, schema=compiled.output_schema)
    runtime.validator.semantic(
        "PT-003",
        output,
        SemanticContext(
            env,
            request.base_version_ref,
            request.approvals,
            request.program_outcome,
            template_body=snapshot.task.body,
        ),
        schema_path=snapshot.template.output_schema,
    )
    return (
        output,
        run.id,
        {
            "source": str(source.id),
            "response_sha256": digest,
            "run": str(run.id),
            "reservations": [str(r.id) for r, _ in rows],
        },
    )
