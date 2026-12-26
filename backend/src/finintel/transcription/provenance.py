"""以发布版本及同内容的实际运行判断文字处理来源，不从费用、改字数或任务名推断。"""

from typing import Literal

from sqlalchemy import ColumnElement, and_, case, or_, select
from sqlalchemy.orm import aliased

from finintel.db.models import AgentRun, Document, DocumentVersion, Task, TaskAttempt


def validated_model(
    version: type[DocumentVersion],
    document: type[Document],
    code: Literal["PT-025", "PT-026"],
) -> ColumnElement[bool]:
    return (
        select(AgentRun.id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(
            AgentRun.id == version.agent_run_id,
            AgentRun.agent_kind == code,
            AgentRun.state == "VALIDATED",
            AgentRun.model_snapshot["provider"].astext.not_in(("", "fake")),
            AgentRun.model_snapshot["simulated"].astext.is_distinct_from("true"),
            Task.content_id == document.content_id,
            Task.kind
            == ("live_segment.correct" if code == "PT-025" else "transcript.reading_layout"),
        )
        .correlate_except(AgentRun, TaskAttempt, Task)
        .exists()
    )


def correction_source(
    version: type[DocumentVersion],
    document: type[Document],
) -> ColumnElement[str]:
    """任务详情按冻结版本、场次进度按当前版本，使用同一判据。"""
    real = and_(
        version.schema_version == "transcript-correction.v1",
        version.payload.contains({"task_code": "PT-025", "simulated": False}),
    )
    # ADR-191 只校时的派生版本没有新调用。仅在同文档、同正文及同负载时继承。
    parent = aliased(DocumentVersion)
    calibrated = (
        select(parent.id)
        .where(
            parent.id == version.parent_version_id,
            parent.document_id == version.document_id,
            parent.origin == "ai",
            parent.schema_version == version.schema_version,
            parent.body == version.body,
            parent.payload == version.payload,
            validated_model(parent, document, "PT-025"),
        )
        .correlate_except(parent)
        .exists()
    )
    return case(
        (version.payload.contains({"simulated": True}), "simulated"),
        (
            and_(
                real,
                version.origin == "system",
                version.agent_run_id.is_(None),
                version.payload.contains({"local_noop": True}),
            ),
            "legacy",
        ),
        (
            and_(
                real,
                ~version.payload.has_key("local_noop"),
                or_(
                    and_(version.origin == "ai", validated_model(version, document, "PT-025")),
                    and_(version.origin == "system", version.agent_run_id.is_(None), calibrated),
                ),
            ),
            "model",
        ),
        else_="unknown",
    )
