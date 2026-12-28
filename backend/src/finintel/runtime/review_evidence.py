"""旧版失败逐笔核验。仅追加展示凭据，不改调度、版本、账本或隐藏状态。"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy import Nullable, Text, cast, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import PromptAnchor
from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Document,
    DocumentVersion,
    LiveSession,
    SourceAnchor,
    Task,
    TaskAttempt,
    ToolCall,
    UsageLedger,
    UsageReservation,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.exception_receipts import OPERATION, receipt_uuid, receipts
from finintel.runtime.summary_receipts import anchor_hash, included
from finintel.runtime.task_delivery import _clear, recovered_failure_clause
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.progress import _current_summary
from finintel.transcription.reading_layout import document_id, target_lines
from finintel.transcription.reading_layout_jobs import Window, read_window
from finintel.transcription.reading_query import current_layouts


def page_included(m: dict[str, Any], lines: tuple[Line, ...]) -> bool:
    keys = {anchor_hash(line): i for i, line in enumerate(lines)}
    if len(keys) != len(lines):
        return False
    if included(m, keys, lines):
        return True
    # 旧 PT-010 在单次请求内将原始引用改为 s1、s2 等，原始 ID 冻结在 location。
    ids = m.get("input_version_ids")
    if not isinstance(ids, list) or not all(isinstance(v, str) for v in ids):
        return False
    wanted = set(ids)
    selected = tuple(line for line in lines if str(line.raw_version_id) in wanted)
    compact = {}
    for i, line in enumerate(selected):
        anchor = PromptAnchor(
            ref=f"s{i + 1}",
            text=line.raw_text,
            location={
                "start_ms": line.start_ms,
                "end_ms": line.end_ms,
                "precision": line.precision,
                "original_ref": str(line.anchor_id),
            },
        )
        compact[canonical_sha256(anchor.model_dump(mode="json"))] = i
    return included(m, compact, selected)


async def call_evidence(db: AsyncSession, t: Task) -> tuple[str, AgentRun | None, list[str]] | None:
    """逐尝试核对直接调用。非预期工具、未结、未知的非对账调用均不推断。"""
    attempts = list(
        await db.scalars(
            select(TaskAttempt).where(TaskAttempt.task_id == t.id).order_by(TaskAttempt.attempt_no)
        )
    )
    if not attempts or attempts[-1].state != "FAILED" or any(not a.ended_at for a in attempts):
        return None
    runs = list(
        await db.scalars(
            select(AgentRun)
            .where(AgentRun.task_attempt_id.in_([a.id for a in attempts]))
            .order_by(AgentRun.created_at, AgentRun.id)
        )
    )
    failure = t.result_manifest.get("failure", {})
    if (
        not isinstance(failure, dict)
        or failure.get("code") != t.control_reason
        or t.result_manifest.get("manual_reconciliation_required")
    ):
        return None
    if not runs:
        # 已核实的宿主编译异常，发生在创建任何运行或预留前。
        if t.control_reason == "EXECUTION_EXCEPTION" and str(failure.get("reason", "")).startswith(
            "NameError: cannot access free variable 'source_runs'"
        ):
            return "local", None, []
        return None
    if await db.scalar(
        select(ToolCall.id).where(ToolCall.agent_run_id.in_([r.id for r in runs])).limit(1)
    ):
        return None
    paid = []
    proofs = []
    for run in runs:
        if (
            run.state == "RUNNING"
            or run.finished_at is None
            or run.model_snapshot.get("simulated")
            or run.model_snapshot.get("provider") == "fake"
        ):
            return None
        rows = (
            await db.execute(
                select(
                    UsageReservation.id,
                    UsageReservation.state,
                    Nullable(UsageLedger.quality),
                    Nullable(UsageLedger.id),
                )
                .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                .where(UsageReservation.agent_run_id == run.id)
                .order_by(UsageReservation.id, UsageLedger.id)
            )
        ).all()
        for reservation, state, quality, entry in rows:
            proofs.append(f"{reservation}/{state}/{quality}/{entry}")
            if state == "released" and entry is None:
                continue
            if state != "settled" or quality not in ("reported", "reconciled"):
                return None
            if run.state == "UNKNOWN_EXTERNAL" and quality != "reconciled":
                return None
            paid.append(run.id)
    last = runs[-1]
    if last.task_attempt_id != attempts[-1].id or set(paid) - {last.id}:
        return None
    if (
        last.agent_kind
        != {
            "live.summary": "PT-004"
            if t.input_manifest.get("semantic_inputs", {}).get("code") == "PT-004"
            else "PT-010",
            "live.topics": "PT-003",
            "transcript.reading_layout": "PT-026",
        }[t.kind]
    ):
        return None
    if not paid:
        if (
            t.kind == "transcript.reading_layout"
            and failure.get("reason") == "ValueError: 语义分段源版本或音频缺口已变化"
        ):
            return "local", last, proofs
        return None
    if last.state == "UNKNOWN_EXTERNAL":
        return "pending", last, proofs
    if last.state == "VALIDATED" and t.control_reason == "PUBLICATION_FAILED":
        return "publication", last, proofs
    if last.state in ("FAILED", "VALIDATED") and failure.get("side_effect_state") in (
        "none",
        "confirmed",
    ):
        return "clear", last, proofs
    return None


async def published(
    db: AsyncSession, task: Task, sid: UUID, run: AgentRun | None
) -> tuple[Task, DocumentVersion] | None:
    spec = task.input_manifest["semantic_inputs"]
    if (
        spec.get("summary_stage")
        or spec.get("timeline_rebuild")
        or spec.get("session_id") != str(sid)
    ):
        return None
    q = (
        select(Task, DocumentVersion)
        .join_from(Task, Document, Document.content_id == Task.content_id)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(
            Task.kind == task.kind,
            Task.content_id == task.content_id,
            Task.created_at > task.created_at,
            Task.state.in_(("SUCCESS", "PARTIAL_SUCCESS")),
            Document.kind == "report",
            Task.result_manifest["result_version_ids"][0].astext == cast(DocumentVersion.id, Text),
            _clear(Task),
            DocumentVersion.payload["task_id"].astext == cast(Task.id, Text),
        )
    )
    row = (await db.execute(q)).one_or_none()
    if (
        not row
        or task.content_id is None
        or not await _current_summary(db, sid, task.content_id, row[0].id)
    ):
        return None
    pub, v = row
    if run:
        if not page_included(
            run.input_manifest, Coverage.model_validate(v.payload["coverage"]).lines
        ):
            return None
    elif not spec.get("digest") or v.input_hash != spec["digest"]:
        return None
    return pub, v


async def layout(db: AsyncSession, task: Task) -> tuple[Task | None, DocumentVersion] | None:
    original = dict(task.input_manifest["semantic_inputs"])
    original.pop("boundary_after", None)
    old = Window.model_validate(original)
    if old.content_id != task.content_id or old.fake_output is not None:
        return None
    part, w = old.part_no, old.window
    doc = await db.get(Document, document_id(old.content_id, part, w))
    if not doc or not doc.current_version_id:
        return None
    v = await db.get(DocumentVersion, doc.current_version_id)
    if not v or v.payload.get("simulated") is not False:
        return None
    later = await db.scalar(
        select(Task)
        .where(
            Task.content_id == task.content_id,
            Task.kind == task.kind,
            Task.created_at > task.created_at,
            Task.state == "SUCCESS",
            _clear(Task),
            Task.result_manifest["result_version_ids"] == func.jsonb_build_array(str(v.id)),
        )
        .order_by(Task.created_at)
    )
    if later is None:
        # 旧版确定性断句直接发布，不存在任务。只接受当时系统新写、当前仍能逐句验证的版本。
        if (
            v.origin != "system"
            or v.agent_run_id is not None
            or v.created_at <= task.created_at
            or "boundary_after" in v.payload
        ):
            return None
    else:
        inputs = dict(later.input_manifest["semantic_inputs"])
        boundary = inputs.pop("boundary_after", None)
        if boundary != v.payload.get("boundary_after"):
            return None
        new = Window.model_validate(inputs)
        if (new.content_id, new.part_no, new.window) != (
            old.content_id,
            part,
            w,
        ) or new.fake_output is not None:
            return None
        if new.digest != v.input_hash:
            return None
    lines = await read_window(db, old.content_id, part, w)
    needed = {line.id for line in target_lines(lines, w) if line.text.strip()}
    if not needed:
        return None
    actual = await current_layouts(db, old.content_id, {(part, w)})
    if not all(
        i in actual
        and actual[i][1].source in ("model", "deterministic", "settled_fallback")
        and actual[i][1].layout_version_id == v.id
        for i in needed
    ):
        return None
    return later, v


async def topics(
    db: AsyncSession, t: Task, sid: UUID, run: AgentRun | None
) -> tuple[Task, DocumentVersion] | None:
    if not run:
        return None
    old = t.input_manifest["semantic_inputs"]
    spec = Task.input_manifest["semantic_inputs"]
    if old.get("session_id") != str(sid) or "base" not in old:
        return None
    rows = await db.execute(
        select(Task, Nullable(AgentRun), DocumentVersion)
        .join(TaskAttempt, TaskAttempt.task_id == Task.id)
        .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(
            DocumentVersion,
            DocumentVersion.id
            == receipt_uuid(Task.result_manifest["result_version_ids"][0].astext),
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Task.content_id == t.content_id,
            Task.kind == t.kind,
            Task.state == "SUCCESS",
            _clear(Task),
            Task.created_at > t.created_at,
            spec["session_id"].astext == str(sid),
            spec["code"].astext == "PT-003",
            spec["base"].astext.is_not_distinct_from(old["base"]),
            TaskAttempt.state == "SUCCEEDED",
            DocumentVersion.origin.in_(("ai", "system")),
            DocumentVersion.schema_version == "timeline-live-v1",
            Document.content_id == t.content_id,
            Document.state == "active",
            Document.kind == "timeline",
        )
        .order_by(Task.created_at, Task.id)
    )
    before = run.input_manifest
    for pub, after, v in rows:
        if v.payload.get("simulated") is not False or pub.result_manifest.get(
            "result_version_ids"
        ) != [str(v.id)]:
            continue
        base = str(v.parent_version_id) if v.parent_version_id else None
        if v.origin == "system":
            # 已结算后走本地摘录，或新一次校验未通过后以原文摘录交付。
            if v.agent_run_id is not None or not pub.result_manifest.get("timeline_warning"):
                continue
            if after is None:
                replacement = pub.input_manifest["semantic_inputs"]
                if not (
                    pub.result_manifest.get("source_task_id")
                    == replacement.get("excerpt_after")
                    == str(t.id)
                    and replacement.get("digest") == old.get("digest")
                    and old.get("digest")
                    and pub.result_manifest.get("timeline_warning") == "SETTLED_ANALYSIS_FAILED"
                ):
                    continue
            elif pub.result_manifest.get("run_id") != str(after.id):
                continue
        elif after is None or v.agent_run_id != after.id:
            continue
        if after and (
            after.state != "VALIDATED"
            or after.agent_kind != "PT-003"
            or after.model_snapshot.get("simulated")
        ):
            continue
        data = after.input_manifest if after else before
        if any(
            x != base
            for x in (old["base"], before.get("base_version_ref"), data.get("base_version_ref"))
        ):
            continue
        first = before["anchors"]["hashes"]
        hashes = data["anchors"]["hashes"]
        if (
            not first
            or not all(isinstance(h, str) and len(h) == 64 for h in hashes)
            or len(before.get("prompt_version_ids", [])) != 3
            or len(data.get("prompt_version_ids", [])) != 3
            or first != hashes[: len(first)]
            or len(hashes) != len(set(hashes))
            or len(hashes) != data["anchors"]["count"]
            or len(first) != before["anchors"]["count"]
        ):
            continue
        if not before.get("input_version_ids") or not set(before["input_version_ids"]) <= set(
            data["input_version_ids"]
        ):
            continue
        inputs = {
            str(k)
            for k in await db.scalars(
                select(VersionInput.input_version_id).where(
                    VersionInput.version_id == v.id, VersionInput.role.in_(("raw_asr", "corrected"))
                )
            )
        }
        refs = {
            str(k)
            for k in await db.scalars(
                select(SourceAnchor.source_version_id)
                .join(VersionCitation, VersionCitation.anchor_id == SourceAnchor.id)
                .where(VersionCitation.version_id == v.id)
            )
        }
        if len(refs & inputs & set(data["input_version_ids"])) == len(hashes) and set(
            data["input_version_ids"]
        ) <= inputs | {base}:
            return pub, v
    return None


async def audit(db: AsyncSession, apply: str | None = None) -> dict[str, Any]:
    await db.execute(
        text(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + (" READ ONLY" if not apply else "")
        )
    )
    await db.execute(text("SET LOCAL lock_timeout='500ms'"))
    await db.execute(text("SET LOCAL statement_timeout='10s'"))
    rows = await db.execute(
        select(Task, LiveSession.id)
        .join(LiveSession, LiveSession.content_id == Task.content_id)
        .where(
            LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
            Task.state == "FAILED",
            Task.kind.in_(("live.summary", "live.topics", "transcript.reading_layout")),
            Task.id.not_in(select(receipts.c.task_id).where(receipts.c.finding != "LOCAL_FAILURE")),
            ~recovered_failure_clause(),
            Task.input_manifest["semantic_inputs"]["code"].astext.is_distinct_from("PT-004"),
        )
        .order_by(Task.id)
    )
    plan: dict[str, dict[str, Any]] = {}
    for task, sid in rows:
        check = await call_evidence(db, task)
        if check is None:
            continue
        basis, run, bills = check
        if task.kind == "live.summary":
            pair: tuple[Task | None, DocumentVersion] | None = await published(db, task, sid, run)
        elif task.kind == "live.topics":
            pair = await topics(db, task, sid, run)
        else:
            pair = await layout(db, task)
        if pair is None and (
            basis not in ("publication", "local")
            or await db.scalar(select(receipts.c.task_id).where(receipts.c.task_id == task.id))
        ):
            continue
        finding = (
            "LOCAL_FAILURE"
            if pair is None
            else "DELIVERED_PENDING"
            if basis == "pending"
            else "BACKFILLED"
        )
        plan[str(task.id)] = {
            "finding": finding,
            "revision": task.revision,
            "publisher": str(pair[0].id) if pair and pair[0] else None,
            "publisher_revision": pair[0].revision if pair and pair[0] else None,
            "version": str(pair[1].id) if pair else None,
            "basis": basis,
            "run": str(run.id) if run else None,
            "evidence": canonical_sha256([bills, run.input_manifest if run else None]),
            "reservation_entries": len(bills),
        }
    digest = canonical_sha256(plan)
    if apply:
        if not plan or digest != apply or len(plan) > 100:
            raise ValueError("核验范围、回执或版本发生变化")
        for key, value in plan.items():
            found = await db.scalar(
                select(Task)
                .where(
                    Task.id == UUID(key), Task.revision == value["revision"], Task.state == "FAILED"
                )
                .with_for_update(nowait=True)
            )
            if found is None:
                raise ValueError("任务修订变化")
            db.add(
                AuditLog(
                    id=UUID(canonical_sha256([key, value])[:32]),
                    actor="operator",
                    operation=OPERATION,
                    object_id=UUID(key),
                    changes={**value, "plan": digest},
                )
            )
        await db.flush()
    return {
        "digest": digest,
        "applied": bool(apply),
        "totals": dict(Counter(r["finding"] for r in plan.values())),
        "tasks": [
            [k[:8], v["basis"], v["finding"], (v["publisher"] or "")[:8]] for k, v in plan.items()
        ],
    }


async def main() -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply")
    args = parser.parse_args()
    database = _database(load_effective_settings(role=Role.API))
    try:
        async with database.session() as db, db.begin():
            result = await audit(db, args.apply)
        print(json.dumps(result))
    finally:
        await database.dispose()


if __name__ == "__main__":
    asyncio.run(main())
