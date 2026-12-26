"""由完成任务的同一事务持锁发布。没有远端调用或独立提交。"""

from uuid import UUID, uuid4

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    RecordingLease,
    RecordingRun,
    SourceAnchor,
    TimelineEntry,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.recording.retirement import session_processing_blocked
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .audio_gaps import audio_gaps
from .delta import (
    Batch,
    Entry,
    Evidence,
    Gap,
    TimelineOperationError,
    consolidate_tail,
    reduce_delta,
    split_across_gaps,
    split_base_across_gaps,
)
from .revision import (
    TimelineInputChanged,
    covers,
    covers_entries,
    missing_entity_baselines,
    read_inputs,
)


def active_session_content(session_id: UUID) -> Select[UUID]:
    """扫描、生成和发布均排除已归档、已归并或已删除全部录制的直播。"""
    return (
        select(LiveSession.content_id)
        .join(Content, Content.id == LiveSession.content_id)
        .where(
            LiveSession.id == session_id,
            ~session_processing_blocked(),
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
        )
    )


async def _lock_session(db: AsyncSession, batch: Batch, content_id: UUID) -> None:
    # PgLeaseStore.acquire 在换代前先锁同一场次。保留场次、内容写互斥和
    # fence 核验，但发布期间不能占住 Collector 续租和写检查点所需的两行。
    # NO KEY UPDATE 同时允许录制登记缺口等操作取得外键 KEY SHARE。
    matched = await db.scalar(
        active_session_content(batch.session_id)
        .where(LiveSession.content_id == content_id)
        .with_for_update(key_share=True)
    )
    if matched is None:
        raise ValueError("会话与内容不匹配")
    lease = await db.scalar(
        select(RecordingLease.fence).where(RecordingLease.session_id == batch.session_id)
    )
    fence = await db.scalar(
        select(RecordingRun.fence)
        .where(RecordingRun.session_id == batch.session_id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if fence != batch.fence or lease not in (None, fence):
        raise ValueError("录制代次已失效")


async def _evidence(db: AsyncSession, content_id: UUID, ids: set[UUID]) -> dict[UUID, Evidence]:
    a = SourceAnchor
    s = TranscriptSegment
    query = (
        select(a.id, a.source_version_id, s.part_no, s.start_ms, s.end_ms)
        .join(DocumentVersion, DocumentVersion.id == a.source_version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(s, s.raw_document_id == Document.id)
        .where(
            a.id.in_(ids),
            Document.kind == "raw_asr",
            Document.content_id == content_id,
            Document.current_version_id == DocumentVersion.id,
            s.content_id == content_id,
            a.start_ms == s.start_ms,
            a.end_ms == s.end_ms,
            a.part_no == s.part_no,
        )
    )
    result = {
        key: Evidence(version, part, start, end)
        for key, version, part, start, end in await db.execute(query)
    }
    if result.keys() != ids:
        raise ValueError("证据不在本场逐字稿内")
    return result


async def _baseline(db: AsyncSession, version: DocumentVersion) -> tuple[Entry, ...]:
    anchors = version.payload["entry_anchors"]
    rows = await db.scalars(
        select(TimelineEntry)
        .where(TimelineEntry.timeline_version_id == version.id)
        .order_by(TimelineEntry.position)
    )
    return tuple(
        Entry(
            row.entry_key,
            row.heading,
            row.summary,
            row.state,
            tuple(UUID(k) for k in anchors[str(row.entry_key)]),
        )
        for row in rows
    )


async def publish(
    db: AsyncSession,
    batch: Batch,
    content_id: UUID,
    *,
    agent_run_id: UUID | None = None,
    simulated: bool = True,
    final_rebuild: bool = False,
) -> UUID:
    schema = "timeline-offline-v1" if simulated else "timeline-live-v1"
    await _lock_session(db, batch, content_id)
    inputs = await read_inputs(db, content_id, set(batch.anchor_ids), lock=True)
    try:
        inputs.check(batch)
    except TimelineInputChanged as exc:
        # 调用期间的迟到修改使原增量过期。保留原调用及费用证据，
        # 按新版本由扫描器重新选窗，禁止将旧结果或摘录套到新输入。
        if simulated or final_rebuild:
            raise
        raise TaskSuperseded(str(exc)) from exc
    digest = canonical_sha256(batch.model_dump(mode="json"))
    document = (
        await db.scalars(
            select(Document)
            .where(Document.content_id == content_id, Document.kind == "timeline")
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if document is None:
        document = Document(id=uuid4(), kind="timeline", content_id=content_id)
    elif document.state != "active":
        raise ValueError("时间轴已归档或不可用")
    parent = document.current_version_id
    version = await db.get(DocumentVersion, parent) if parent else None
    # 人工另存可能沿用相同输入摘要，不能把人工版本当作自动任务产物。
    if version and (version.origin == "human" or version.schema_version != schema):
        raise ValueError("禁止覆盖人工或不兼容版本")
    if version and version.input_hash == digest:
        return version.id
    if batch.delta["base_version_ref"] != (str(parent) if parent else None):
        raise ValueError("时间轴基线已变化")
    rebuilt: set[UUID] = set()
    if batch.rebuild_entities:
        if not version or not covers_entries(batch, version.payload["entry_anchors"]):
            raise ValueError("补齐实体摘要须更新所有受影响主题")
        rebuilt = missing_entity_baselines(version).intersection(batch.anchor_ids)
        if not rebuilt:
            raise ValueError("缺少需要重新核验的历史锚点")
    base = await _baseline(db, version) if version else ()
    ids = set(batch.anchor_ids).union(*(row.anchors for row in base))
    evidence = await _evidence(db, content_id, ids)
    # 由宿主合并录制缺口，任何批次无法隐去已有录制断流。
    gaps = list(batch.missing_ranges)
    for gap in await audio_gaps(db, batch.session_id):
        if gap.end_ms is None:
            if any(ref.end_ms > gap.start_ms for ref in evidence.values()):
                raise ValueError("断流结束时间未知")
            continue
        closed = Gap(start_ms=gap.start_ms, end_ms=gap.end_ms, reason=gap.reason)
        if closed not in gaps:
            gaps.append(closed)
    if base and not final_rebuild:
        base, split_mapping = split_base_across_gaps(base, evidence, tuple(gaps))
    else:
        split_mapping = {}
    if final_rebuild and (
        simulated or not version or not agent_run_id or not set(ids).issubset(batch.anchor_ids)
    ):
        raise ValueError("整场重建必须保留全部历史证据")
    try:
        ranged = batch.model_copy(update={"missing_ranges": tuple(gaps)})
        entries, mapping = reduce_delta(
            () if final_rebuild else base,
            ranged if final_rebuild else split_across_gaps(ranged, evidence),
            evidence,
        )
        mapping = {**split_mapping, **mapping}
    except ValueError as exc:
        if simulated or final_rebuild:
            raise
        reasons = {
            "主题不在当前版本中": "UNKNOWN_ENTRY",
            "不能延伸已关闭主题": "CLOSED_ENTRY",
            "已关闭主题不能再打开": "REOPEN_ENTRY",
            "重复 local_key": "DUPLICATE_KEY",
            "主题跨越缺口，须拆分": "CROSSES_GAP",
        }
        raise TimelineOperationError(reasons.get(str(exc), "INVALID_DELTA")) from exc
    used = {a for entry in entries for a in entry.anchors}
    late = []
    if version:
        incoming = [evidence[a] for a in set(batch.anchor_ids) & used]
        for raw in version.payload["missing_ranges"]:
            old = Gap.model_validate(raw)
            if old in gaps:
                continue
            if covers(old, incoming):
                late.append(old)
            else:
                gaps.append(old)
        if late:
            # 模型可用 APPEND 补写过去的主题，按真实证据位置重新排序。
            entries.sort(key=lambda e: e.bounds(evidence, tuple(gaps))[:2])
    if final_rebuild:
        if used != set(batch.anchor_ids) or any(e.state != "closed" for e in entries):
            raise ValueError("整场时间轴缺少闭合引用")
        by_anchor = {a: str(e.key) for e in entries for a in e.anchors}
        mapping = {
            str(old.key): list(dict.fromkeys(by_anchor[a] for a in old.anchors)) for old in base
        }
    elif not simulated and not late:
        entries = consolidate_tail(
            base, entries, batch.model_copy(update={"missing_ranges": tuple(gaps)}), evidence
        )
    corrections = dict(version.payload.get("corrected_versions", {})) if version else {}
    hashes = dict(version.payload.get("anchor_entity_hashes", {})) if version else {}
    for key in used.intersection(batch.anchor_ids):
        hashes[str(key)] = inputs.anchor_hashes[key]
        if key in inputs.corrected:
            corrections[str(key)] = str(inputs.corrected[key])
        else:
            corrections.pop(str(key), None)
    corrections = {str(a): corrections[str(a)] for a in used if str(a) in corrections}
    if not entries:
        raise ValueError("空时间轴不发布")
    db.add(document)
    await db.flush()
    revision = DocumentVersion(
        id=uuid4(),
        document_id=document.id,
        revision=version.revision + 1 if version else 1,
        parent_version_id=parent,
        origin="ai" if agent_run_id else "system",
        agent_run_id=agent_run_id,
        schema_version=schema,
        input_hash=digest,
        payload={
            "simulated": simulated,
            "corrected_versions": corrections,
            **({"rebuilt_entity_anchors": sorted(map(str, rebuilt))} if rebuilt else {}),
            "input_entity_hash": inputs.entity_hash,
            "anchor_entity_hashes": {str(a): hashes[str(a)] for a in used if str(a) in hashes},
            "filled_ranges": [item.model_dump() for item in late],
            "entry_anchors": {str(e.key): list(map(str, e.anchors)) for e in entries},
            "missing_ranges": [g.model_dump() for g in gaps],
            "entry_mapping": mapping,
            "continuity_notes": batch.delta["continuity_notes"],
        },
    )
    db.add(revision)
    await db.flush()
    anchored: dict[UUID, None] = {}
    for position, entry in enumerate(entries):
        part, start, end = entry.bounds(evidence, tuple(gaps))
        db.add(
            TimelineEntry(
                timeline_version_id=revision.id,
                entry_key=entry.key,
                position=position,
                part_no=part,
                start_ms=start,
                end_ms=end,
                anchor_id=entry.anchors[0],
                heading=entry.heading,
                summary=entry.summary,
                state=entry.state,
            )
        )
        anchored.update(dict.fromkeys(entry.anchors))
    for position, key in enumerate(anchored):
        db.add(VersionCitation(version_id=revision.id, position=position, anchor_id=key))
    for source in {ref.version_id for ref in evidence.values()}:
        db.add(VersionInput(version_id=revision.id, input_version_id=source, role="raw_asr"))
    for corrected_id in set(corrections.values()):
        db.add(
            VersionInput(
                version_id=revision.id, input_version_id=UUID(corrected_id), role="corrected"
            )
        )
    document.current_version_id = revision.id
    await db.flush()
    topic = EventTopic.TIMELINE_UPDATED if parent else EventTopic.TIMELINE_CREATED
    if any(op["op"] == "MERGE" for op in batch.delta["operations"]):
        topic = EventTopic.TIMELINE_MERGED
    await DomainEventWriter().append(
        db,
        topic=topic,
        object_id=document.id,
        payload={
            "content_id": content_id,
            "version_id": revision.id,
            "document_id": document.id,
            "base_version_id": parent,
        },
    )
    return revision.id
