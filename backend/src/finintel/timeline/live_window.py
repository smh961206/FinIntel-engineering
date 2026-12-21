"""准备 PT-003 新增证据窗口。只读，不生成主题或推进消费进度。"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    RecordingGap,
    RecordingRun,
    SourceAnchor,
    TranscriptSegment,
)

from .delta import Batch
from .persistence import active_session_content
from .revision import read_inputs


@dataclass(frozen=True)
class LiveWindow:
    session_id: UUID
    content_id: UUID
    fence: int
    base: UUID | None
    anchor_ids: tuple[UUID, ...]
    corrected: dict[UUID, UUID]
    entity_hash: str | None

    def replay(self, delta: dict[str, Any]) -> Batch:
        if delta["base_version_ref"] != (str(self.base) if self.base else None):
            raise ValueError("回放基线不匹配")
        return Batch(
            session_id=self.session_id,
            fence=self.fence,
            anchor_ids=self.anchor_ids,
            corrected=self.corrected,
            entity_hash=self.entity_hash,
            delta=delta,
        )


async def next_window(
    db: AsyncSession, session_id: UUID, *, limit: int = 8, simulated: bool = True
) -> LiveWindow | None:
    """以已发布主题的引用为准，合并同一分部的相邻分片，下播时允许不足 30 秒的尾窗。"""
    if not 1 <= limit <= 64:
        raise ValueError("窗口大小无效")
    content = await db.scalar(active_session_content(session_id))
    if content is None:
        return None
    fence = await db.scalar(
        select(RecordingRun.fence)
        .where(RecordingRun.session_id == session_id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if fence is None:
        return None
    doc = await db.scalar(
        select(Document).where(Document.kind == "timeline", Document.content_id == content)
    )
    base = doc.current_version_id if doc else None
    used: set[UUID] = set()
    if doc:
        head = await db.get(DocumentVersion, base) if base else None
        if (
            doc.state != "active"
            or not head
            or head.origin == "human"
            or head.schema_version != ("timeline-offline-v1" if simulated else "timeline-live-v1")
        ):
            return None
        used = {UUID(a) for refs in head.payload["entry_anchors"].values() for a in refs}
    s, a = TranscriptSegment, SourceAnchor
    query = (
        select(s.part_no, s.sequence_no, s.start_ms, s.end_ms, a.id)
        .select_from(s)
        .join(Document, Document.id == s.raw_document_id)
        .join(a, a.source_version_id == Document.current_version_id)
        .where(
            s.content_id == content,
            Document.content_id == content,
            Document.kind == "raw_asr",
            a.part_no == s.part_no,
            a.start_ms == s.start_ms,
            a.end_ms == s.end_ms,
            # 空识别保留原始证据，但不能充当 PT-003 引用。先过滤再分页，
            # 后续仍按原序号和时间断开，不能将静音两侧拼成连续窗口。
            a.quote_text.regexp_match("[^[:space:]]"),
            a.id.not_in(used),
        )
        .order_by(s.part_no, s.sequence_no, a.id)
        .limit(limit + 1)
    )
    rows = (await db.execute(query)).all()
    if not rows:
        return None
    first = rows[0]
    ids = [first.id]
    end = first.end_ms
    for row in rows[1:]:
        if (
            len(ids) == limit
            or end - first.start_ms >= 60000
            or row.part_no != first.part_no
            or row.sequence_no != first.sequence_no + len(ids)
            or row.start_ms != end
        ):
            break
        ids.append(row.id)
        end = row.end_ms
    if await db.scalar(
        select(RecordingGap.id).where(
            RecordingGap.session_id == session_id,
            RecordingGap.start_ms < end,
            (RecordingGap.end_ms.is_(None) | (RecordingGap.end_ms > first.start_ms)),
        )
    ):
        return None
    state = await db.scalar(select(LiveSession.state).where(LiveSession.id == session_id))
    if (
        end - first.start_ms < 30000
        and len(ids) == len(rows)
        and len(ids) < limit
        and state not in ("FINALIZING", "CLOSED")
    ):
        return None
    inputs = await read_inputs(db, content, set(ids))
    return LiveWindow(
        session_id, content, fence, base, tuple(ids), inputs.corrected, inputs.entity_hash
    )
