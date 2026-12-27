"""逐字稿报告的当前版本、引用及搜索投影。"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    RecordingRun,
    Report,
    SearchChunk,
    TimelineEntry,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic
from finintel.summary_phases import LIVE_EXCERPT_HEADING as LIVE_EXCERPT_HEADING

from .coverage import Coverage
from .delta import Batch
from .final_coalesce import final_timeline_entries
from .persistence import publish
from .report_index import segment
from .revision import read_inputs
from .summary_view import (
    ASSEMBLY_NOTE,
    LOCAL_ASSEMBLY_NOTE,
    PROJECTION,
    require_readable,
    summary_view,
)
from .transcript_final import WORKFLOW, ReplayReport, ready_coverage

LEGACY_REBUILD_NOTE = "下播后按冻结逐字稿重建全场主题（大主题 3 分钟归并 v2）"
REBUILD_NOTE = "下播后按冻结逐字稿重建全场主题（保留大主题边界，约 3～5 分钟）"
FINAL_REBUILD_NOTES = (REBUILD_NOTE, LEGACY_REBUILD_NOTE)
FINAL_EXCERPT_HEADING = "逐字稿摘录"


def closed_timeline_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """关场重建只改直播中的摘录标题，不改引用和原文。"""
    if entry.get("heading") == LIVE_EXCERPT_HEADING:
        return {**entry, "heading": FINAL_EXCERPT_HEADING}
    return entry


def timeline_needs_final(
    notes: object, headings: tuple[str, ...], *, origin: str, schema: str
) -> bool:
    """机器时间轴尚未按关场报告重建，或仍保留直播中的摘录标题。"""
    if origin == "human" or schema != "timeline-live-v1":
        return False
    recorded = notes if isinstance(notes, list) else []
    return (
        not any(note in recorded for note in FINAL_REBUILD_NOTES)
        or LIVE_EXCERPT_HEADING in headings
    )


def has_complete_timeline_inputs(coverage: Coverage, timeline: object) -> bool:
    """本地重建只接受完整且有序的已校验条目，不能把空报告时间轴当作输入。"""
    if not isinstance(timeline, (list, tuple)):
        return False
    refs: list[str] = []
    for entry in timeline:
        if not isinstance(entry, dict):
            return False
        anchors = entry.get("anchor_refs")
        if not isinstance(anchors, list) or not all(isinstance(ref, str) for ref in anchors):
            return False
        refs.extend(anchors)
    return refs == [str(line.anchor_id) for line in coverage.lines]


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
    db: AsyncSession, result: ReplayReport, base: UUID | None, task_id: UUID, run_id: UUID | None
) -> dict[str, object]:
    coverage = result.coverage
    session, content = coverage.session_id, coverage.content_id
    if await ready_coverage(db, session, lock=True, frozen=True) != coverage:
        raise ValueError("覆盖已变化")
    doc, head = await current(db, session, content, lock=True)
    if (head.id if head else None) != base:
        raise ValueError("报告基线已变化")
    # 与任务成功写入同一事务。即使是本地汇编也须有正式来源、正文、引用和版本。
    if run_id is None and not any(
        note in result.report["limitations"] for note in (ASSEMBLY_NOTE, LOCAL_ASSEMBLY_NOTE)
    ):
        raise ValueError("总结缺少模型运行或本地汇编来源")
    view = summary_view(result, session_id=session, content_id=content).model_copy(
        update={"simulated": False}
    )
    require_readable(view)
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
            "projection": PROJECTION,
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


async def current_timeline(
    db: AsyncSession, content_id: UUID, *, lock: bool = False
) -> DocumentVersion | None:
    query = (
        select(DocumentVersion)
        .join(Document, Document.current_version_id == DocumentVersion.id)
        .where(
            Document.content_id == content_id,
            Document.kind == "timeline",
            Document.state == "active",
        )
    )
    return (await db.scalars(query.with_for_update() if lock else query)).one_or_none()


async def needs_final_timeline(db: AsyncSession, content_id: UUID) -> bool:
    head = await current_timeline(db, content_id)
    if not head:
        return False
    headings = tuple(
        await db.scalars(
            select(TimelineEntry.heading).where(TimelineEntry.timeline_version_id == head.id)
        )
    )
    return timeline_needs_final(
        head.payload.get("continuity_notes"),
        headings,
        origin=head.origin,
        schema=head.schema_version,
    )


async def rebuild_timeline_entries(
    db: AsyncSession,
    coverage: Coverage,
    timeline: Sequence[dict[str, Any]],
    run_id: UUID,
) -> UUID | None:
    """按冻结覆盖和最终分窗结果替换机器时间轴；已重建时返回现有版本。"""
    head = await current_timeline(db, coverage.content_id, lock=True)
    if not head or head.origin == "human" or head.schema_version != "timeline-live-v1":
        return None
    headings = tuple(
        await db.scalars(
            select(TimelineEntry.heading).where(TimelineEntry.timeline_version_id == head.id)
        )
    )
    if not timeline_needs_final(
        head.payload.get("continuity_notes"),
        headings,
        origin=head.origin,
        schema=head.schema_version,
    ):
        return head.id
    fence = await db.scalar(
        select(RecordingRun.fence)
        .where(RecordingRun.session_id == coverage.session_id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    ids = tuple(line.anchor_id for line in coverage.lines)
    if not fence or not has_complete_timeline_inputs(coverage, list(timeline)):
        raise ValueError("整场时间轴输入不完整")
    inputs = await read_inputs(db, coverage.content_id, set(ids))
    batch = Batch(
        session_id=coverage.session_id,
        fence=fence,
        anchor_ids=ids,
        corrected=inputs.corrected,
        entity_hash=inputs.entity_hash,
        delta={
            "base_version_ref": str(head.id),
            "operations": [
                {"op": "APPEND", "local_key": str(i), "entry": closed_timeline_entry(e)}
                for i, e in enumerate(timeline)
            ],
            "continuity_notes": [REBUILD_NOTE],
        },
    )
    return await publish(
        db, batch, coverage.content_id, simulated=False, agent_run_id=run_id, final_rebuild=True
    )


async def rebuild_timeline(db: AsyncSession, result: ReplayReport, run_id: UUID) -> UUID | None:
    """只替换活跃的机器时间轴。历史键通过相同原始锚点映射至闭合主题。"""
    # 报告里保存的是已经完成最终归并的结果。重放时保留原条目，不能再用旧
    # 三分钟规则把新策略下独立的大主题重新拼接。
    entries = final_timeline_entries(
        result.coverage,
        ({"entries": list(result.timeline)},),
        normalize_headings=False,
    )
    return await rebuild_timeline_entries(db, result.coverage, entries, run_id)
