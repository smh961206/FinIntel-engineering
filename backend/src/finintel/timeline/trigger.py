"""只对有显式 PT-003 回放样本的会话发现修订。"""

import asyncio
from dataclasses import dataclass
from functools import cache
from uuid import UUID

from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import AIResources
from finintel.db.models import Document, DocumentVersion, TimelineEntry
from finintel.runtime.config import discover_config_root
from finintel.runtime.service import TaskRuntime

from . import timeline_draft
from .delta import Batch
from .live_window import next_window
from .persistence import _lock_session, active_session_content
from .revision import WINDOW_SIZE, Inputs, covers_entries, missing_entity_baselines, read_inputs


@cache
def _validator() -> Draft202012Validator:
    resources = AIResources(discover_config_root())
    template = resources.manifest.template("PT-003")
    return Draft202012Validator(resources.schema(template.output_schema))


async def _head(db: AsyncSession, content: UUID) -> DocumentVersion | None:
    return await db.scalar(
        select(DocumentVersion)
        .join(Document, Document.current_version_id == DocumentVersion.id)
        .where(
            Document.kind == "timeline",
            Document.state == "active",
            Document.content_id == content,
            DocumentVersion.origin != "human",
            DocumentVersion.schema_version == "timeline-offline-v1",
        )
    )


def _changed(head: DocumentVersion, current: Inputs) -> set[UUID]:
    corrections = head.payload.get("corrected_versions", {})
    hashes = head.payload.get("anchor_entity_hashes", {})
    # 旧版没有逐锚点实体摘要，未知值不能当作原本无关联。
    return {
        key
        for key, digest in current.anchor_hashes.items()
        if corrections.get(str(key))
        != (str(current.corrected[key]) if key in current.corrected else None)
        or (str(key) in hashes and hashes[str(key)] != digest)
    }


async def changed_anchors(db: AsyncSession, content_id: UUID) -> tuple[UUID, ...]:
    """供离线宿主列出需要准备回放样本的已有证据。"""
    head = await _head(db, content_id)
    if not head:
        return ()
    ids = {UUID(ref) for row in head.payload["entry_anchors"].values() for ref in row}
    return tuple(sorted(_changed(head, await read_inputs(db, content_id, ids))))


@dataclass(frozen=True)
class RevisionWindow:
    base_version_id: UUID
    entry_keys: tuple[UUID, ...]
    anchor_ids: tuple[UUID, ...]


def _windows(
    base: UUID, rows: list[UUID], entries: dict[str, list[str]], changed: set[UUID]
) -> tuple[RevisionWindow, ...]:
    # 按首次出现的顺序收集每个锚点的全部受影响主题。相同锚点不可拆到不同窗口，
    # 否则第一批发布就会推进该锚点的摘要，导致其他主题漏修。
    positions = {key: i for i, key in enumerate(rows)}
    affected: dict[UUID, set[UUID]] = {}
    for key in rows:
        for ref in entries[str(key)]:
            anchor = UUID(ref)
            if anchor in changed:
                affected.setdefault(anchor, set()).add(key)
    if affected.keys() != changed:
        raise ValueError("待修订锚点缺少对应主题")
    windows: list[RevisionWindow] = []
    keys: set[UUID] = set()
    anchors: list[UUID] = []

    def append_window() -> None:
        ordered = tuple(sorted(keys, key=positions.__getitem__))
        windows.append(RevisionWindow(base, ordered, tuple(anchors)))

    for anchor, related in affected.items():
        if len(related) > WINDOW_SIZE:
            raise ValueError("单个锚点关联主题超出窗口，须单独复核")
        if len(keys | related) > WINDOW_SIZE:
            append_window()
            keys.clear()
            anchors.clear()
        keys.update(related)
        anchors.append(anchor)
    if keys:
        append_window()
    return tuple(windows)


async def revision_windows(
    db: AsyncSession, content_id: UUID, *, include_missing: bool = False
) -> tuple[RevisionWindow, ...]:
    """仅为当前基线规划窗口。每次发布后须重新读取基线并冻结样本。"""
    head = await _head(db, content_id)
    if not head:
        return ()
    entries = head.payload["entry_anchors"]
    ids = {UUID(ref) for row in entries.values() for ref in row}
    pending = _changed(head, await read_inputs(db, content_id, ids))
    if include_missing:
        pending.update(missing_entity_baselines(head))
    if not pending:
        return ()
    rows = await db.scalars(
        select(TimelineEntry.entry_key)
        .where(TimelineEntry.timeline_version_id == head.id)
        .order_by(TimelineEntry.position)
    )
    return _windows(head.id, list(rows), entries, pending)


async def _match(db: AsyncSession, batch: Batch) -> UUID | None:
    content = await db.scalar(active_session_content(batch.session_id))
    if not content:
        return None
    head = await _head(db, content)
    if not head or batch.delta["base_version_ref"] != str(head.id):
        return None
    if not covers_entries(batch, head.payload["entry_anchors"]):
        return None
    await _lock_session(db, batch, content)
    ids = set(batch.anchor_ids)
    current = await read_inputs(db, content, ids)
    current.check(batch)
    changed = _changed(head, current)
    if batch.rebuild_entities:
        missing = missing_entity_baselines(head) & ids
        if not missing:
            return None
        changed.update(missing)
    return content if changed == ids else None


def covers_increment(batch: Batch) -> bool:
    # 增量入口以已引用锚点作为进度，遗漏时不能推进基线或重复创建空版本。
    cited: set[str] = set()
    for operation in batch.delta["operations"]:
        if operation["op"] in ("APPEND", "UPDATE", "MERGE"):
            cited.update(operation["entry"]["anchor_refs"])
        elif operation["op"] == "EXTEND":
            cited.update(operation["anchor_refs"])
        elif operation["op"] == "SPLIT":
            for entry in operation["entries"]:
                cited.update(entry["anchor_refs"])
        elif operation["op"] != "CLOSE":
            return False
    return cited == set(map(str, batch.anchor_ids))


async def _match_increment(db: AsyncSession, batch: Batch) -> UUID | None:
    if batch.rebuild_entities:
        return None
    if not covers_increment(batch):
        return None
    window = await next_window(db, batch.session_id)
    if not window or window.anchor_ids != batch.anchor_ids:
        return None
    if window.replay(batch.delta) != batch:
        return None
    await _lock_session(db, batch, window.content_id)
    return window.content_id


async def scan_revisions(
    runtime: TaskRuntime, samples: tuple[Batch, ...], *, include_new: bool = False
) -> tuple[UUID, ...]:
    """每场每轮只选一个匹配批次。重复扫描沿用业务幂等键。"""
    if len(samples) > 32:
        raise ValueError("单页最多 32 个修订样本")
    if not samples:
        return ()
    validator = await asyncio.to_thread(_validator)
    tasks: dict[UUID, UUID] = {}
    for batch in samples:
        if batch.session_id in tasks or not validator.is_valid(batch.delta):
            continue
        try:
            async with runtime.database.session() as db:
                content = await _match(db, batch)
                if content is None and include_new:
                    content = await _match_increment(db, batch)
        except (KeyError, TypeError, ValueError):
            # 结构不合法或样本已过期，不能把旧模型输出套到新输入上。
            continue
        if content:
            task = await runtime.create_task(timeline_draft(content, batch))
            tasks[batch.session_id] = task.task.id
    return tuple(tasks.values())
