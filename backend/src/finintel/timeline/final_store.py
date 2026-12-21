"""逐字稿报告的当前版本、引用及搜索投影。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    Report,
    SearchChunk,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .report_index import segment
from .summary_view import summary_view
from .transcript_final import WORKFLOW, ReplayReport, ready_coverage


async def current(
    db: AsyncSession, session: UUID, content: UUID, *, lock: bool = False
) -> tuple[Document | None, DocumentVersion | None]:
    query = (
        select(Document)
        .join(Report, Report.document_id == Document.id)
        .where(
            Report.report_key == f"{WORKFLOW}:{session}",
            Report.content_id == content,
            Report.kind == "live_transcript",
        )
    )
    doc = (await db.scalars(query.with_for_update() if lock else query)).one_or_none()
    if not doc:
        return None, None
    head = await db.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
    if (
        doc.content_id != content
        or doc.kind != "report"
        or doc.state != "active"
        or not head
        or head.document_id != doc.id
        or head.origin != "ai"
        or head.schema_version != WORKFLOW
    ):
        raise ValueError("报告已人工修改、归档或版本不兼容")
    return doc, head


async def publish_report(
    db: AsyncSession, result: ReplayReport, base: UUID | None, task_id: UUID, run_id: UUID
) -> dict[str, object]:
    coverage = result.coverage
    session, content = coverage.session_id, coverage.content_id
    if await ready_coverage(db, session, lock=True) != coverage:
        raise ValueError("覆盖已变化")
    doc, head = await current(db, session, content, lock=True)
    if (head.id if head else None) != base:
        raise ValueError("报告基线已变化")
    if not doc:
        doc = Document(kind="report", content_id=content)
        db.add(doc)
        await db.flush()
        db.add(
            Report(
                document_id=doc.id,
                content_id=content,
                kind="live_transcript",
                report_key=f"{WORKFLOW}:{session}",
            )
        )
    view = summary_view(result, session_id=session, content_id=content).model_copy(
        update={"simulated": False}
    )
    blocks = (view.brief, *view.sections)
    texts = [f"{b.heading}\n{b.text}" for b in blocks]
    version = DocumentVersion(
        document_id=doc.id,
        revision=head.revision + 1 if head else 1,
        parent_version_id=base,
        origin="ai",
        schema_version=WORKFLOW,
        input_hash=result.input_hash,
        agent_run_id=run_id,
        body="\n\n".join([view.title, *texts, *view.limitations]),
        payload={
            **result.model_dump(mode="json"),
            "view": view.model_dump(mode="json"),
            "task_id": str(task_id),
            "partial": view.partial,
            "simulated": False,
        },
    )
    db.add(version)
    await db.flush()
    for pos, line in enumerate(view.citations):
        db.add(VersionCitation(version_id=version.id, position=pos, anchor_id=line.anchor_id))
    for line in coverage.lines:
        for role, key in (
            ("raw_asr", line.raw_version_id),
            ("corrected", line.corrected_version_id),
        ):
            if key:
                db.add(VersionInput(version_id=version.id, input_version_id=key, role=role))
    for pos, (block, text) in enumerate(zip(blocks, texts, strict=True)):
        db.add(
            SearchChunk(
                version_id=version.id,
                index_revision=WORKFLOW,
                chunk_no=pos,
                anchor_id=block.anchor_ids[0] if len(block.anchor_ids) == 1 else None,
                body=text,
                segmented_text=segment(text),
            )
        )
    doc.current_version_id = version.id
    await db.flush()
    for topic in (EventTopic.REPORT_UPDATED, EventTopic.INDEX_UPDATED):
        await DomainEventWriter().append(
            db,
            topic=topic,
            object_id=doc.id,
            payload={"resource_id": doc.id, "version_id": version.id, "revision": version.revision},
        )
    return {"result_version_ids": [str(version.id)], "partial": view.partial}
