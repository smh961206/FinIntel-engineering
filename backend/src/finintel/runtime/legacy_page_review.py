"""仅核验明确指定、已删除场次的 PT-004 发布失败。禁止重发或更改账本。"""

import argparse
import asyncio
import json
from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Document,
    DocumentVersion,
    LiveSession,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.history import visible
from finintel.live_health import reconciliation_clause
from finintel.recording.retirement import LIVE_DELETE_PREFIX
from finintel.runtime.exception_receipts import OPERATION, receipts
from finintel.runtime.exception_review import change_review, read_reviews
from finintel.runtime.review_evidence import call_evidence, page_included
from finintel.runtime.task_delivery import _clear
from finintel.timeline.coverage import Coverage
from finintel.timeline.progress import _current_summary


def covering_pages(
    source: dict[str, Any], pages: list[tuple[int, UUID, dict[str, Any]]]
) -> list[str]:
    """仅在同组后继页内按序覆盖原窗口，拒绝重复、逆序及版本缺失。"""
    wanted = source["anchors"]["hashes"]
    versions = source["input_version_ids"]
    if (
        not wanted
        or not versions
        or len(set(wanted)) != len(wanted)
        or len(wanted) != source["anchors"]["count"]
    ):
        return []
    selected = []
    seen = []
    inputs = set()
    positions: set[int] = set()
    for index, key, manifest in sorted(pages, key=lambda p: p[0]):
        hashes = manifest["anchors"]["hashes"]
        overlap = [h for h in hashes if h in wanted]
        if not overlap:
            continue
        if (
            index in positions
            or (positions and index - 1 not in positions)
            or len(hashes) != manifest["anchors"]["count"]
            or len(set(hashes)) != len(hashes)
        ):
            return []
        positions.add(index)
        seen.extend(overlap)
        selected.append(str(key))
        inputs.update(manifest["input_version_ids"])
    return selected if seen == wanted and set(versions) <= inputs else []


async def evidence(db: AsyncSession, t: Task, sid: UUID) -> dict[str, Any]:
    check = await call_evidence(db, t)
    if check is None or check[0] != "publication" or not t.content_id:
        raise ValueError("原调用未确认")
    _, run, bills = check
    if run is None:
        raise ValueError("缺少原调用")
    src = run.input_manifest
    if (
        run.agent_kind != "PT-004"
        or len(bills) != 1
        or len(src.get("prompt_version_ids", [])) != 3
        or t.result_manifest.get("output")
        or t.result_manifest.get("result_version_ids")
        or t.input_manifest["semantic_inputs"].get("session_id") != str(sid)
    ):
        raise ValueError("原任务证据不完整")
    ledger = await db.scalar(
        select(UsageLedger.id)
        .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
        .where(
            UsageReservation.agent_run_id == run.id,
            UsageReservation.state == "settled",
            UsageLedger.quality == "reported",
            UsageLedger.provider_request_id != "",
        )
    )
    if not ledger:
        raise ValueError("缺少供应商用量回执")
    version = (
        await db.scalars(
            select(DocumentVersion)
            .join(Document, Document.current_version_id == DocumentVersion.id)
            .where(
                Document.content_id == t.content_id,
                Document.kind == "report",
                Document.state == "active",
                DocumentVersion.schema_version == "transcript_final_v1",
                DocumentVersion.created_at > t.created_at,
            )
        )
    ).one()
    owner = UUID(version.payload["task_id"])
    lines = Coverage.model_validate(version.payload["coverage"]).lines
    if not page_included(src, lines) or not await _current_summary(db, sid, t.content_id, owner):
        raise ValueError("后续正式稿未覆盖原输入")
    spec = Task.input_manifest["semantic_inputs"]
    rows = await db.execute(
        select(Task, AgentRun)
        .join_from(Task, TaskAttempt, TaskAttempt.task_id == Task.id)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(
            Task.content_id == t.content_id,
            Task.kind == t.kind,
            Task.created_at > t.created_at,
            Task.state == "SUCCESS",
            _clear(Task),
            spec["code"].astext == "PT-004",
            spec["session_id"].astext == str(sid),
            TaskAttempt.state == "SUCCEEDED",
            AgentRun.state == "VALIDATED",
            AgentRun.agent_kind == "PT-004",
            UsageReservation.state == "settled",
            UsageLedger.quality == "reported",
            UsageLedger.provider_request_id != "",
        )
    )
    groups: dict[str, list[tuple[int, UUID, dict[str, Any]]]] = defaultdict(list)
    for pub, after in rows.unique():
        meta = pub.input_manifest["semantic_inputs"]
        manifest = after.input_manifest
        if (
            not meta.get("digest")
            or type(meta.get("page")) is not int
            or meta["page"] < 0
            or pub.result_manifest.get("run_id") != str(after.id)
            or not pub.result_manifest.get("output")
            or after.model_snapshot.get("simulated")
            or after.model_snapshot.get("provider") == "fake"
            or manifest.get("prompt_version_ids") != src["prompt_version_ids"]
        ):
            continue
        groups[meta["digest"]].append((meta["page"], pub.id, manifest))
    for digest in sorted(groups):
        matches = covering_pages(src, groups[digest])
        if matches:
            return dict(
                finding="LOCAL_FAILURE",
                basis="legacy_page_reported",
                revision=t.revision,
                run=str(run.id),
                ledger=str(ledger),
                report=str(version.id),
                pages=matches,
                evidence=canonical_sha256([src, bills, digest]),
            )
    raise ValueError("缺少有序后继页")


async def review(db: AsyncSession, ids: list[UUID], apply: str | None) -> dict[str, Any]:
    if not 1 <= len(ids) <= 10 or len(set(ids)) != len(ids):
        raise ValueError("请指定一至十个不同任务")
    await db.execute(
        text(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + (" READ ONLY" if not apply else "")
        )
    )
    await db.execute(text("SET LOCAL lock_timeout='400ms'"))
    await db.execute(text("SET LOCAL statement_timeout='12s'"))
    tasks = []
    plan = {}
    for key in sorted(ids):
        q = (
            select(Task, LiveSession.id)
            .join_from(Task, LiveSession, LiveSession.content_id == Task.content_id)
            .where(
                Task.id == key,
                Task.kind == "live.summary",
                Task.state == "FAILED",
                Task.control_reason == "PUBLICATION_FAILED",
                Task.input_manifest["semantic_inputs"]["code"].astext == "PT-004",
                visible("task", Task.id),
                ~visible("live", LiveSession.id),
                LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
                select(AuditLog.id)
                .where(
                    AuditLog.actor == "local",
                    AuditLog.operation == "delete_live_record",
                    AuditLog.object_id == LiveSession.id,
                )
                .correlate(LiveSession)
                .exists(),
            )
        )
        if apply:
            q = q.with_for_update(of=Task, nowait=True)
        task, sid = (await db.execute(q)).one()
        if await db.scalar(
            select(receipts.c.task_id).where(
                receipts.c.task_id == key, receipts.c.finding == "LOCAL_FAILURE"
            )
        ):
            continue
        if not await db.scalar(select(Task.id).where(Task.id == key, reconciliation_clause())):
            raise ValueError("任务不在待核范围")
        if apply:
            (
                await db.scalars(
                    select(Setting)
                    .where(Setting.key == LIVE_DELETE_PREFIX + str(sid))
                    .with_for_update(nowait=True)
                )
            ).one()
        plan[str(key)] = await evidence(db, task, sid)
        tasks.append(task)
    digest = canonical_sha256(plan)
    if apply:
        if not plan or apply != digest:
            raise ValueError("核验范围或证据已变化")
        for entry_id, value in plan.items():
            db.add(
                AuditLog(
                    id=UUID(canonical_sha256([entry_id, value])[:32]),
                    actor="operator",
                    operation=OPERATION,
                    object_id=UUID(entry_id),
                    changes={**value, "plan": digest},
                )
            )
        await db.flush()
        reviews = await read_reviews(db, tasks, set(), set())
        for t in tasks:
            tag = reviews[t.id].tag
            if not tag:
                raise ValueError("不具备归档条件")
            await change_review(db, t.id, True, tag)
        await db.flush()
    return {
        "digest": digest,
        "applied": bool(apply),
        "pages": {k[:8]: [p[:8] for p in v["pages"]] for k, v in plan.items()},
    }


async def main() -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", type=UUID, nargs="+")
    parser.add_argument("--apply")
    args = parser.parse_args()
    database = _database(load_effective_settings(role=Role.API))
    try:
        async with database.session() as db, db.begin():
            result = await review(db, args.ids, args.apply)
        print(json.dumps(result))
    finally:
        await database.dispose()


if __name__ == "__main__":
    asyncio.run(main())
