"""只读历史投影。运维核验不能放开调度、费用或重新发送。"""

from typing import Any
from typing import cast as typed

from sqlalchemy import ColumnElement, Text, and_, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import aliased

from finintel.db.models import (
    AgentRun,
    AuditLog,
    Document,
    DocumentVersion,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)

OPERATION = "live.exception_evidence.v1"
REVIEW_KEY = "task.exception.review."


def receipt_uuid(value: Any) -> Any:
    # 保护坏清单，保持版本主键列可用索引。
    return case(
        (value.regexp_match("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"), cast(value, UUID))
    )


def _receipts() -> Any:
    old = aliased(Task, name="review_source")
    publisher = aliased(Task, name="review_output")
    data = AuditLog.changes
    version = DocumentVersion
    legacy = and_(
        old.kind.in_(("live.summary", "live.analysis")),
        func.coalesce(old.input_manifest["semantic_inputs"]["code"].astext, "") == "PT-004",
    )
    validated = (
        select(UsageLedger.id)
        .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            TaskAttempt.task_id == old.id,
            TaskAttempt.state == "FAILED",
            AgentRun.id == receipt_uuid(data["run"].astext),
            AgentRun.state == "VALIDATED",
            AgentRun.agent_kind == "PT-004",
            UsageReservation.state == "settled",
            UsageLedger.id == receipt_uuid(data["ledger"].astext),
            UsageLedger.quality == "reported",
            UsageLedger.provider_request_id != "",
        )
        .correlate(old, AuditLog)
        .exists()
    )
    # 任务和交付版本均为不可变凭据。版本切离、任务修订或费用再次未决时停止复用。
    return (
        select(
            old.id.label("task_id"),
            data["finding"].astext.label("finding"),
            publisher.id.label("publisher"),
        )
        .select_from(AuditLog)
        .join(old, old.id == AuditLog.object_id)
        .outerjoin(
            publisher,
            and_(
                publisher.id == receipt_uuid(data["publisher"].astext),
                publisher.content_id == old.content_id,
                publisher.kind == old.kind,
                publisher.created_at > old.created_at,
                publisher.state.in_(("SUCCESS", "PARTIAL_SUCCESS")),
                data["publisher_revision"] == func.to_jsonb(publisher.revision),
                publisher.result_manifest["result_version_ids"]
                == func.jsonb_build_array(data["version"].astext),
            ),
        )
        .outerjoin(version, version.id == receipt_uuid(data["version"].astext))
        .outerjoin(Document, Document.id == version.document_id)
        .where(
            AuditLog.operation == OPERATION,
            AuditLog.actor == "operator",
            old.state == "FAILED",
            data["revision"] == func.to_jsonb(old.revision),
            or_(
                and_(
                    data["finding"].astext == "LOCAL_FAILURE",
                    data["publisher"].astext.is_(None),
                    or_(
                        ~legacy,
                        and_(
                            old.control_reason == "PUBLICATION_FAILED",
                            data["basis"].astext == "legacy_page_reported",
                            validated,
                        ),
                    ),
                ),
                and_(
                    data["finding"].astext.in_(("BACKFILLED", "DELIVERED_PENDING")),
                    or_(
                        publisher.id.is_not(None),
                        and_(
                            old.kind == "transcript.reading_layout",
                            data["publisher"].astext.is_(None),
                            Document.kind == "transcript",
                            version.origin == "system",
                            version.agent_run_id.is_(None),
                            version.schema_version == "transcript-reading.v1",
                            version.created_at > old.created_at,
                        ),
                    ),
                    Document.content_id == old.content_id,
                    Document.state == "active",
                    version.payload["simulated"].astext == "false",
                    or_(
                        Document.current_version_id == version.id,
                        and_(
                            old.kind == "live.topics",
                            Document.kind == "timeline",
                            version.schema_version == "timeline-live-v1",
                        ),
                    ),
                ),
            ),
        )
        .cte()
    )


receipts = _receipts()


def evidence(task: Any, *findings: str) -> ColumnElement[bool]:
    return typed(
        ColumnElement[bool],
        task.id.in_(select(receipts.c.task_id).where(receipts.c.finding.in_(findings))),
    )


def archive_marker() -> ColumnElement[bool]:
    return (
        select(Setting.id)
        .where(
            Setting.key == REVIEW_KEY + cast(Task.id, Text),
            Setting.value["archived"].astext == "true",
            Setting.value["revision"] == func.to_jsonb(Task.revision),
        )
        .correlate(Task)
        .exists()
    )
