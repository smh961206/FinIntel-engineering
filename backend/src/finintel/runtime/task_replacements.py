"""输入换版的只读后继关系。只有已落地且对用户可见的结果才能作为跳转目标。"""

from uuid import UUID

from sqlalchemy import Text, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.selectable import CTE

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    Task,
    TaskAttempt,
    VersionCitation,
)
from finintel.history import visible
from finintel.runtime.exception_receipts import receipt_uuid as _uuid
from finintel.runtime.task_delivery import _clear, _json


def replacements(ids: list[UUID] | None = None) -> CTE:
    later = aliased(Task)
    a = Task.input_manifest["semantic_inputs"]
    b = later.input_manifest["semantic_inputs"]
    v = DocumentVersion
    validated = and_(
        v.origin == "ai",
        AgentRun.state == "VALIDATED",
        TaskAttempt.task_id == later.id,
        TaskAttempt.state == "SUCCEEDED",
        TaskAttempt.ended_at.is_not(None),
    )
    layout = and_(
        Task.kind == "transcript.reading_layout",
        a["content_id"].astext == cast(Task.content_id, Text),
        a["content_id"] == b["content_id"],
        a["part_no"].astext.regexp_match("^[0-9]+$"),
        a["part_no"] == b["part_no"],
        a["window"].astext.regexp_match("^[0-9]+$"),
        a["window"] == b["window"],
        Document.kind == "transcript",
        Document.current_version_id == v.id,
        v.schema_version == "transcript-reading.v1",
        v.input_hash == b["digest"].astext,
        func.jsonb_typeof(v.payload["annotations"]) == "object",
        or_(
            and_(validated, AgentRun.agent_kind == "PT-026"),
            and_(v.origin == "system", v.agent_run_id.is_(None)),
        ),
    )
    topic = and_(
        Task.kind == "live.topics",
        a["code"].astext == "PT-003",
        a["code"] == b["code"],
        a["session_id"] == b["session_id"],
        a["session_id"].astext == cast(LiveSession.id, Text),
        a["base"] == b["base"],
        func.coalesce(func.to_jsonb(v.parent_version_id), _json(None)) == b["base"],
        Document.kind == "timeline",
        v.schema_version == "timeline-live-v1",
        validated,
        AgentRun.agent_kind == "PT-003",
        select(VersionCitation.version_id).where(VersionCitation.version_id == v.id).exists(),
    )
    versions = later.result_manifest["result_version_ids"]
    query = (
        select(Task.id.label("prior"), later.id.label("successor"))
        .join(later, and_(later.content_id == Task.content_id, later.kind == Task.kind))
        .join(LiveSession, LiveSession.content_id == Task.content_id)
        .join(v, v.id == _uuid(versions[0].astext))
        .join(Document, Document.id == v.document_id)
        .outerjoin(AgentRun, AgentRun.id == v.agent_run_id)
        .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            Task.state == "CANCELLED",
            Task.control_reason == "input_superseded",
            Task.result_manifest["superseded"] == _json(True),
            later.state == "SUCCESS",
            later.created_at > Task.created_at,
            later.control_reason.is_(None),
            _clear(Task),
            _clear(later),
            a["digest"].astext != "",
            b["digest"].astext != "",
            a["digest"] != b["digest"],
            visible("task", later.id),
            visible("live", LiveSession.id),
            Document.content_id == Task.content_id,
            Document.state == "active",
            versions == func.jsonb_build_array(cast(v.id, Text)),
            v.payload["simulated"] == _json(False),
            or_(layout, topic),
        )
        .ext(distinct_on(Task.id))
        .order_by(Task.id, later.created_at, later.id)
    )
    if ids is not None:
        query = query.where(Task.id.in_(ids))
    return query.cte()


async def read_replacements(db: AsyncSession, tasks: list[Task]) -> dict[UUID, UUID]:
    ids = [t.id for t in tasks if t.state == "CANCELLED" and t.control_reason == "input_superseded"]
    if not ids:
        return {}
    pairs = replacements(ids)
    return {a: b for a, b in await db.execute(select(pairs.c.prior, pairs.c.successor))}
