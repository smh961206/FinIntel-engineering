"""只读回放已经发布的整场报告，不读取模型草稿或创建评测凭据。"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    Content,
    Document,
    DocumentVersion,
    PromptVersion,
    Report,
    Task,
    TaskAttempt,
)


class SnapshotBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SummarySection(SnapshotBase):
    phase: str
    heading: str
    text: str
    references: int
    timeline_copy: bool


class SummarySnapshot(SnapshotBase):
    revision: int
    prompt_revision: int
    version_id: UUID
    sample_hash: str
    model: str
    compact: bool
    title: str
    brief: str
    sections: list[SummarySection]


class SummaryHistory(SnapshotBase):
    items: list[SummarySnapshot]


def summarize(
    payload: dict[str, Any],
    *,
    revision: int,
    prompt_revision: int,
    version_id: UUID,
    model: str,
    compact: bool,
) -> SummarySnapshot:
    view = payload["view"]
    timeline = {row["summary"].strip() for row in payload["timeline"]}
    phases = {"结论": "综述", "专题": "综述", "要点": "补充", "回应": "补充", "详述": "详述"}
    sections = []
    for block in view["sections"]:
        tag, sep, title = block["heading"].partition("｜")
        phase = phases.get(tag) if sep else None
        sections.append(
            SummarySection(
                phase=phase or "其他",
                heading=title if phase else block["heading"],
                text=block["text"],
                references=len(set(block["anchor_ids"])),
                timeline_copy=block["text"].strip() in timeline,
            )
        )
    return SummarySnapshot(
        revision=revision,
        prompt_revision=prompt_revision,
        version_id=version_id,
        sample_hash=canonical_sha256(payload["coverage"]),
        model=model,
        compact=compact,
        title=view["title"],
        brief=view["brief"]["text"],
        sections=sections,
    )


async def read_history(db: AsyncSession, template_id: UUID, content_id: UUID) -> SummaryHistory:
    inputs = Task.input_manifest["semantic_inputs"]
    rows = await db.execute(
        select(
            DocumentVersion.id,
            DocumentVersion.revision,
            DocumentVersion.payload,
            PromptVersion.revision,
            AgentRun.model_snapshot["model_id"].astext,
            inputs["compact"].as_boolean(),
        )
        .select_from(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(Report, Report.document_id == Document.id)
        .join(Content, Content.id == Report.content_id)
        .join(AgentRun, AgentRun.id == DocumentVersion.agent_run_id)
        .join(AgentPromptVersion, AgentPromptVersion.agent_run_id == AgentRun.id)
        .join(PromptVersion, PromptVersion.id == AgentPromptVersion.prompt_version_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(
            Content.id == content_id,
            Content.archived_at.is_(None),
            Document.content_id == content_id,
            Document.state == "active",
            Report.kind == "live_transcript",
            DocumentVersion.origin == "ai",
            DocumentVersion.schema_version == "transcript_final_v1",
            DocumentVersion.payload["simulated"].as_boolean().is_(False),
            AgentRun.agent_kind == "PT-010",
            AgentRun.state == "VALIDATED",
            AgentRun.model_snapshot["provider"].astext == "deepseek",
            PromptVersion.template_id == template_id,
            Task.content_id == content_id,
            (inputs["edition"].astext == "详述")
            | (
                (inputs["summary_stage"].astext == "regenerate")
                & (AgentRun.model_snapshot["request_profile"].astext == "detail")
            ),
        )
        .order_by(DocumentVersion.revision.desc())
        .limit(20)
    )
    return SummaryHistory(
        items=[
            summarize(
                payload,
                revision=revision,
                prompt_revision=prompt_revision,
                version_id=version_id,
                model=model or "未知",
                compact=bool(compact),
            )
            for version_id, revision, payload, prompt_revision, model, compact in rows
            if payload.get("view") and payload.get("coverage", {}).get("lines")
        ]
    )
