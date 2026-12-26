"""增量批次使用的校对稿、实体快照和迟到分片边界。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import PromptEntity
from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    Document,
    DocumentVersion,
    FinancialEntity,
    SourceAnchor,
    TranscriptSegment,
    VersionCitation,
    VersionEntity,
    VersionInput,
)

from .delta import Batch, Evidence, Gap

WINDOW_SIZE = 5


class TimelineInputChanged(ValueError):
    """已核实原稿的校对版本或实体快照与本批冻结值不同。"""


def covers_entries(batch: Batch, entries: dict[str, list[str]]) -> bool:
    # 仅支持定点 UPDATE。所有涉及这些锚点的主题须在同一批次更新。
    refs = {str(key) for key in batch.anchor_ids}
    expected = {
        key: refs.intersection(row) for key, row in entries.items() if refs.intersection(row)
    }
    if not expected or len(expected) > WINDOW_SIZE or set.union(*expected.values()) != refs:
        return False
    for op in batch.delta["operations"]:
        if op["op"] != "UPDATE" or set(op["entry"]["anchor_refs"]) != expected.pop(
            op["entry_ref"], None
        ):
            return False
    return not expected


def missing_entity_baselines(head: DocumentVersion) -> set[UUID]:
    """不存在的键表示历史未知。显式 null 表示该锚点已核验且无实体。"""
    hashes = head.payload.get("anchor_entity_hashes", {})
    return {
        UUID(ref)
        for refs in head.payload["entry_anchors"].values()
        for ref in refs
        if ref not in hashes
    }


@dataclass(frozen=True)
class Inputs:
    # 校对版本按原始锚点索引。原始引用及定位保持不变。
    corrected: dict[UUID, UUID]
    text: dict[UUID, str]
    entities: tuple[PromptEntity, ...]
    entity_hash: str | None
    anchor_hashes: dict[UUID, str | None]

    def check(self, batch: Batch) -> None:
        if batch.corrected != self.corrected or batch.entity_hash != self.entity_hash:
            raise TimelineInputChanged("校对版本或实体输入已变化，须重新编译增量")


async def read_inputs(
    db: AsyncSession, content: UUID, ids: set[UUID], *, lock: bool = False
) -> Inputs:
    raw = (
        select(
            SourceAnchor.id, SourceAnchor.source_version_id, TranscriptSegment.corrected_document_id
        )
        .select_from(SourceAnchor)
        .join(DocumentVersion, DocumentVersion.id == SourceAnchor.source_version_id)
        .join(TranscriptSegment, TranscriptSegment.raw_document_id == DocumentVersion.document_id)
        .join(Document, Document.id == TranscriptSegment.raw_document_id)
        .where(
            SourceAnchor.id.in_(ids),
            TranscriptSegment.content_id == content,
            Document.content_id == content,
            Document.kind == "raw_asr",
            Document.state == "active",
            Document.current_version_id == DocumentVersion.id,
        )
        .order_by(TranscriptSegment.id)
    )
    if lock:
        raw = raw.with_for_update(of=(TranscriptSegment, Document))
    selected = {key: (version, doc) for key, version, doc in await db.execute(raw)}
    if selected.keys() != ids:
        raise ValueError("逐字稿不属于当前内容或原稿已失效")
    docs = {doc for _, doc in selected.values() if doc is not None}
    corrected: dict[UUID, UUID] = {}
    text: dict[UUID, str] = {}
    if docs:
        query = (
            select(
                Document.id,
                DocumentVersion.id,
                DocumentVersion.body,
                VersionInput.input_version_id,
                VersionCitation.anchor_id,
            )
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .join(VersionInput, VersionInput.version_id == DocumentVersion.id)
            .join(VersionCitation, VersionCitation.version_id == DocumentVersion.id)
            .where(
                Document.content_id == content,
                Document.kind == "transcript",
                Document.state == "active",
                Document.id.in_(docs),
                VersionInput.role == "raw_asr",
                VersionCitation.anchor_id.in_(ids),
            )
            .order_by(Document.id)
        )
        if lock:
            query = query.with_for_update(of=Document)
        for doc, version, body, source, anchor in await db.execute(query):
            if selected[anchor] == (source, doc):
                corrected[anchor] = version
                text[anchor] = body
        if corrected.keys() != {key for key, (_, doc) in selected.items() if doc is not None}:
            raise ValueError("校对稿缺少原始版本或引用，或校对稿已失效")
    versions = {corrected.get(key, raw_id) for key, (raw_id, _) in selected.items()}
    if lock and versions:
        # 即使原先没有关联，也要先锁父版本。新关联外键检查需取得 KEY SHARE。
        await db.execute(
            select(DocumentVersion.id)
            .where(DocumentVersion.id.in_(versions))
            .order_by(DocumentVersion.id)
            .with_for_update()
        )
    entity_rows = (
        select(VersionEntity.version_id, VersionEntity.role, FinancialEntity)
        .join(FinancialEntity, FinancialEntity.id == VersionEntity.entity_id)
        .where(VersionEntity.version_id.in_(versions))
        .order_by(VersionEntity.version_id, VersionEntity.role, FinancialEntity.id)
    )
    if lock:
        entity_rows = entity_rows.with_for_update(read=True)
    entities: dict[UUID, PromptEntity] = {}
    links = []
    per_version: dict[UUID, list[list[str]]] = {}
    for version, role, item in await db.execute(entity_rows):
        entities[item.id] = PromptEntity(ref=str(item.id), name=item.name, namespace=item.namespace)
        links.append(
            [str(version), role, str(item.id), item.name, item.namespace, item.external_key]
        )
        per_version.setdefault(version, []).append(links[-1])
    hashes = {version: canonical_sha256(rows) for version, rows in per_version.items()}
    return Inputs(
        corrected,
        text,
        tuple(entities.values()),
        canonical_sha256(links) if links else None,
        {key: hashes.get(corrected.get(key, raw_id)) for key, (raw_id, _) in selected.items()},
    )


async def freeze_inputs(db: AsyncSession, content_id: UUID, batch: Batch) -> Batch:
    """由宿主在创建任务前调用，变化后的校对或实体形成不同的幂等键。"""
    inputs = await read_inputs(db, content_id, set(batch.anchor_ids))
    return batch.model_copy(
        update={"corrected": inputs.corrected, "entity_hash": inputs.entity_hash}
    )


def covers(gap: Gap, evidence: list[Evidence]) -> bool:
    """必须由实际引用的连续证据完整覆盖，才能消除旧的转写缺口。"""
    cursor = gap.start_ms
    for ref in sorted(evidence, key=lambda e: e.start_ms):
        if ref.start_ms > cursor:
            return False
        cursor = max(cursor, ref.end_ms)
        if cursor >= gap.end_ms:
            return True
    return False
