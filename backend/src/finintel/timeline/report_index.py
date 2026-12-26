"""本地合成部分报告的版本化文本投影。没有向量调用。"""

import asyncio
import logging
import re
from uuid import UUID

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from finintel.db.models import (
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    RecordingRun,
    Report,
    SearchChunk,
    Task,
    VersionCitation,
)
from finintel.recording.retirement import session_processing_blocked
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .partial_report import KIND as REPORT_KIND
from .partial_report import SCHEMA

logger = logging.getLogger(__name__)
KIND = "live.partial_report.index"
REVISION = "live-partial-text-v1"
_TOKEN = re.compile(r"[\u3400-\u9fff]+|[A-Za-z0-9]+(?:[.][A-Za-z0-9]+)*")
type Piece = tuple[str, UUID | None, str]


def segment(text: str) -> str:
    """仅为本地样本提供中文相邻双字、单字和连续英文数字词元。"""
    tokens: list[str] = []
    for token in _TOKEN.findall(text):
        if token.isascii():
            tokens.append(token.lower())
        else:
            tokens.extend(token)
            tokens.extend(token[i : i + 2] for i in range(len(token) - 1))
    return " ".join(tokens)


def pieces(body: str, sections: list[dict[str, object]], refs: list[UUID]) -> list[Piece]:
    """完整保留正文。统计与局限没有单一来源，不借用首条原文的锚点。"""
    if not refs or len(refs) != len(sections):
        raise ValueError("引用数量不符")
    excerpts = []
    for section, anchor in zip(sections, refs, strict=True):
        if section["anchor_refs"] != [str(anchor)]:
            raise ValueError("原稿引用不符")
        excerpts.append(f"{section['heading']}\n\n{section['text']}")
    suffix = "\n\n" + "\n\n".join(excerpts)
    if not body.endswith(suffix) or len(body) <= len(suffix):
        raise ValueError("正文与摘录不符")
    header = body[: -len(suffix)]
    rows: list[Piece] = []
    for i in range(0, len(header), 512):
        part = header[i : i + 512]
        rows.append((part, None, segment(part)))
    rows.extend((text, ref, segment(text)) for text, ref in zip(excerpts, refs, strict=True))
    return rows


def _current() -> Select[DocumentVersion, UUID]:
    runs = select(RecordingRun.id).where(RecordingRun.session_id == LiveSession.id)
    return (
        select(DocumentVersion, Content.id)
        .select_from(Report)
        .join(Document, Document.id == Report.document_id)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .join(Content, Content.id == Report.content_id)
        .join(LiveSession, LiveSession.content_id == Content.id)
        .join(Task, cast(Task.id, String) == DocumentVersion.payload["task_id"].as_string())
        .where(
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            ~session_processing_blocked(),
            Document.content_id == Content.id,
            Document.kind == "report",
            Document.state == "active",
            Report.kind == "live_partial",
            Report.report_key == "offline:live:partial:" + cast(LiveSession.id, String),
            DocumentVersion.document_id == Document.id,
            DocumentVersion.origin == "ai",
            DocumentVersion.schema_version == SCHEMA,
            DocumentVersion.payload.contains({"simulated": True, "partial": True}),
            Task.kind == REPORT_KIND,
            Task.content_id == Content.id,
            Task.state == "PARTIAL_SUCCESS",
            Task.result_manifest["result_version_ids"][0].as_string()
            == cast(DocumentVersion.id, String),
            runs.exists(),
            ~runs.where(~RecordingRun.process_info.contains({"synthetic": True})).exists(),
        )
    )


async def index_page(
    runtime: TaskRuntime, *, after: UUID | None = None, limit: int = 8
) -> UUID | None:
    """以文档版本为游标。缺失任务按确定性业务键补建，不重复投递。"""
    if not 1 <= limit <= 100:
        raise ValueError("报告索引批次大小无效")
    version = DocumentVersion.id
    indexed = select(SearchChunk.id).where(
        SearchChunk.version_id == version, SearchChunk.index_revision == REVISION
    )
    query = (
        _current()
        .with_only_columns(version, Content.id)
        .where(~indexed.exists())
        .order_by(version)
        .limit(limit)
    )
    if after:
        query = query.where(version > after)
    async with runtime.database.session() as db:
        rows = (await db.execute(query)).all()
    for key, content in rows:
        try:
            await runtime.create_task(
                TaskDraft(
                    kind=KIND,
                    queue="indexing",
                    workflow_key="live_final",
                    workflow_version="0.5",
                    scope_key=str(key),
                    node_id="index_initial_report",
                    content_id=content,
                    handler=KIND,
                    config_signature=REVISION,
                    semantic_inputs={
                        "version_id": str(key),
                        "content_id": str(content),
                        "index_revision": REVISION,
                    },
                )
            )
        except Exception as exc:
            # 单个版本失败留待下一轮重扫，避免阻塞后续版本。
            logger.warning("部分报告索引待复核 version=%s error=%s", key, type(exc).__name__)
    return rows[-1][0] if len(rows) == limit else None


async def _source(
    db: AsyncSession, key: UUID, content: UUID, *, lock: bool = False
) -> tuple[DocumentVersion, list[UUID]]:
    query = _current().where(DocumentVersion.id == key, Content.id == content)
    if lock:
        query = query.with_for_update(of=(Content, Document, Report))
    version = await db.scalar(query)
    if not version:
        raise ValueError("离线报告已变化")
    refs = list(
        await db.scalars(
            select(VersionCitation.anchor_id)
            .where(VersionCitation.version_id == key)
            .order_by(VersionCitation.position)
        )
    )
    return version, refs


class ReportIndexHandler:
    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        try:
            spec = context.manifest["semantic_inputs"]
            if (
                context.task_kind != KIND
                or not isinstance(spec, dict)
                or spec.get("index_revision") != REVISION
            ):
                raise ValueError("索引配置不匹配")
            key, content = UUID(spec["version_id"]), UUID(spec["content_id"])
            async with context.runtime.database.session() as db:
                version, refs = await _source(db, key, content)
            rows = await asyncio.to_thread(
                pieces, version.body, version.payload["report"]["sections"], refs
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise WorkerExecutionError(
                "INVALID_REPORT_INDEX",
                "部分报告不可索引",
                retryable=False,
                side_effect_state="none",
            ) from exc

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if task.content_id != content or task.input_manifest != context.manifest:
                raise ValueError("索引任务已变化")
            current, citations = await _source(db, key, content, lock=True)
            if (
                current.body != version.body
                or current.payload != version.payload
                or refs != citations
            ):
                raise ValueError("索引来源已变化")
            db.add_all(
                SearchChunk(
                    version_id=key,
                    index_revision=REVISION,
                    chunk_no=i,
                    anchor_id=anchor,
                    body=text,
                    segmented_text=tokens,
                )
                for i, (text, anchor, tokens) in enumerate(rows)
            )
            await db.flush()
            await DomainEventWriter().append(
                db,
                topic=EventTopic.INDEX_UPDATED,
                object_id=current.document_id,
                payload={
                    "resource_id": current.document_id,
                    "version_id": key,
                    "revision": current.revision,
                },
            )
            return {
                "version_id": str(key),
                "index_revision": REVISION,
                "chunk_count": len(rows),
                "simulated": True,
            }

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=promote)
