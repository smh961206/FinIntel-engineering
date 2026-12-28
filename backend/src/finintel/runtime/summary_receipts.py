"""核验旧版自动分页面向新报告的材料覆盖，追加只读展示回执。"""

from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy import Text, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import PromptAnchor
from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Document,
    DocumentVersion,
    LiveSession,
    Task,
    TaskAttempt,
)
from finintel.runtime.task_delivery import _clear, _summary, recovered_failure_clause
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.progress import _current_summary


def anchor_hash(line: Line) -> str:
    anchor = PromptAnchor(
        ref=str(line.anchor_id),
        text=line.raw_text,
        location={"start_ms": line.start_ms, "end_ms": line.end_ms, "precision": line.precision},
    )
    return canonical_sha256(anchor.model_dump(mode="json"))


def included(manifest: dict[str, Any], keys: dict[str, int], lines: tuple[Line, ...]) -> bool:
    anchors = manifest.get("anchors")
    if not isinstance(anchors, dict):
        return False
    hashes = anchors.get("hashes")
    if (
        not isinstance(hashes, list)
        or not hashes
        or type(anchors.get("count")) is not int
        or len(hashes) != anchors.get("count")
    ):
        return False
    if not all(isinstance(h, str) and h in keys for h in hashes):
        return False
    seq = [keys[h] for h in hashes]
    if seq != sorted(set(seq)):
        return False
    versions = {
        str(v) for i in seq for v in (lines[i].raw_version_id, lines[i].corrected_version_id) if v
    }
    return sorted(versions) == manifest.get("input_version_ids")


async def record_pages(db: AsyncSession, apply: str | None = None) -> dict[str, Any]:
    await db.execute(
        text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" + ("" if apply else " READ ONLY"))
    )
    await db.execute(text("SET LOCAL lock_timeout='500ms'"))
    await db.execute(text("SET LOCAL statement_timeout='9s'"))
    spec = Task.input_manifest["semantic_inputs"]
    failures = (
        await db.execute(
            select(
                Task.id,
                Task.revision,
                Task.content_id,
                Task.created_at,
                spec["session_id"].astext,
                AgentRun.id,
                AgentRun.input_manifest,
                Task.control_reason,
            )
            .join(TaskAttempt, TaskAttempt.task_id == Task.id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .where(
                Task.state == "FAILED",
                Task.kind == "live.summary",
                spec["code"].astext == "PT-010",
                spec["timeline_rebuild"].astext.is_(None),
                spec["summary_stage"].astext.is_(None),
                spec["page"].astext.regexp_match("^[0-9]+$"),
                Task.control_reason.in_(
                    ("SUMMARY_TRUNCATED", "ANALYSIS_FAILED", "INVALID_ANALYSIS")
                ),
                TaskAttempt.state == "FAILED",
                TaskAttempt.ended_at.is_not(None),
                AgentRun.agent_kind == "PT-010",
                AgentRun.state.in_(("FAILED", "VALIDATED")),
                AgentRun.finished_at.is_not(None),
                _clear(Task),
                ~recovered_failure_clause(),
            )
            .order_by(Task.id, AgentRun.id)
        )
    ).all()
    plan: dict[UUID, dict[str, Any]] = {}
    for cid in {r[2] for r in failures}:
        row = (
            await db.execute(
                select(LiveSession.id, DocumentVersion, Task)
                .join_from(LiveSession, Document, Document.content_id == LiveSession.content_id)
                .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
                .join(Task, Task.content_id == LiveSession.content_id)
                .where(
                    LiveSession.content_id == cid,
                    Document.kind == "report",
                    DocumentVersion.schema_version == "transcript_final_v1",
                    Task.kind == "live.summary",
                    Task.state.in_(("SUCCESS", "PARTIAL_SUCCESS")),
                    Task.result_manifest["result_version_ids"][0].astext
                    == DocumentVersion.id.cast(Text),
                    _clear(Task),
                    _summary(Task, chapters=False),
                )
            )
        ).one_or_none()
        if not row:
            continue
        sid, version, pub = row
        if not await _current_summary(db, sid, cid, pub.id):
            continue
        lines = Coverage.model_validate(version.payload["coverage"]).lines
        keys = {anchor_hash(line): i for i, line in enumerate(lines)}
        if len(keys) != len(lines):
            continue
        for task_id, rev, content, created, session, run, manifest, reason in failures:
            if content != cid or str(sid) != session or created >= pub.created_at:
                continue
            if not included(manifest, keys, lines):
                continue
            plan[task_id] = {
                "revision": rev,
                "publisher": str(pub.id),
                "version": str(version.id),
                "run": str(run),
                "reason": reason,
                "anchors": manifest["anchors"]["count"],
                "evidence": canonical_sha256([manifest["anchors"], manifest["input_version_ids"]]),
            }
    digest = canonical_sha256({str(k): v for k, v in sorted(plan.items())})
    if apply is not None:
        if not plan or digest != apply or len(plan) > 150:
            raise ValueError("核验计划已变化、为空或超过单批上限")
        for key, evidence in plan.items():
            db.add(
                AuditLog(
                    actor="operator",
                    operation="summary.verified_legacy_page",
                    object_id=key,
                    changes={**evidence, "plan": digest},
                )
            )
        await db.flush()
    return {
        "digest": digest,
        "applied": apply is not None,
        "count": len(plan),
        "by_reason": dict(Counter(x["reason"] for x in plan.values())),
        "by_publisher": dict(Counter(x["publisher"][:8] for x in plan.values())),
    }
