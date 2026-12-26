"""准备 PT-003 新增证据窗口。只读，不生成主题或推进消费进度。"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    RecordingRun,
    SourceAnchor,
    Task,
    TranscriptSegment,
)
from finintel.live_health import blocks_text_closeout
from finintel.live_policy import authorized_session

from .audio_gaps import audio_gaps
from .delta import Batch
from .gap_policy import MAX_BRIDGEABLE_GAP_MS
from .persistence import active_session_content
from .revision import read_inputs

# 直播增量按 3～5 分钟归并一段新增逐字稿。单条主题最多引用 50 个锚点，
# 锚点上限与输出 Schema 保持一致，避免一个窗口的单一主题无法合法引用。
MIN_LIVE_WINDOW_MS = 180_000
MAX_LIVE_WINDOW_MS = 300_000
MAX_WINDOW_ANCHORS = 50


@dataclass(frozen=True)
class WindowCandidate:
    id: UUID
    part_no: int
    sequence_no: int
    start_ms: int
    end_ms: int
    # 补算时已引用的锚点仍会保留在原始分片序列中，但不会进入新窗口。
    # 这个标记描述当前候选与上一个未引用候选之间是否仍属于同一连续区间；
    # None 表示普通实时候选，继续按序号和时间严格检查。
    follows_previous: bool | None = None


def unused_window_candidates(
    rows: Sequence[WindowCandidate], used: set[UUID]
) -> list[WindowCandidate]:
    """从完整原始序列选出未引用候选，并保留跨越已引用锚点的连续性。"""
    result: list[WindowCandidate] = []
    previous: WindowCandidate | None = None
    broken = False
    for row in rows:
        if previous is not None and (
            row.part_no != previous.part_no
            or row.sequence_no != previous.sequence_no + 1
            or row.start_ms != previous.end_ms
        ):
            broken = True
        if row.id not in used:
            result.append(
                WindowCandidate(
                    row.id,
                    row.part_no,
                    row.sequence_no,
                    row.start_ms,
                    row.end_ms,
                    (not broken) if result else None,
                )
            )
            broken = False
        previous = row
    return result


def select_live_window(
    rows: Sequence[WindowCandidate],
    *,
    limit: int = MAX_WINDOW_ANCHORS,
    closing: bool = False,
) -> tuple[tuple[UUID, ...], int] | None:
    """纯选择逻辑：连续累计 3～5 分钟；直播中不足 3 分钟等待，下播允许短尾窗。"""
    if not 1 <= limit <= MAX_WINDOW_ANCHORS:
        raise ValueError("窗口大小无效")
    if not rows:
        return None
    first = rows[0]
    ids = [first.id]
    end = first.end_ms

    def bridgeable(row: WindowCandidate) -> bool:
        gap = row.start_ms - end
        return row.part_no == first.part_no and 0 < gap <= MAX_BRIDGEABLE_GAP_MS

    for row in rows[1:]:
        if (
            len(ids) >= limit
            or row.end_ms - first.start_ms > MAX_LIVE_WINDOW_MS
            or row.part_no != first.part_no
            or (
                row.follows_previous is False and not bridgeable(row)
                if row.follows_previous is not None
                else row.sequence_no != first.sequence_no + len(ids) or row.start_ms != end
            )
        ):
            break
        ids.append(row.id)
        end = row.end_ms
    if (
        end - first.start_ms < MIN_LIVE_WINDOW_MS
        and len(ids) == len(rows)
        and len(ids) < limit
        and not closing
    ):
        return None
    return tuple(ids), end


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


async def _pending_inputs(
    db: AsyncSession,
    content: UUID,
    session: UUID,
    segments: tuple[UUID, ...],
    uncorrected: tuple[tuple[str, str, str], ...],
    *,
    account_mode: bool,
) -> bool:
    """只等本窗会改变 PT-003 输入的任务，已失败和待对账的校对不阻塞原稿。"""
    pending = select(Task.id).where(
        Task.content_id == content,
        Task.kind.in_(("live_segment.correct", "live_segment.classify_entities")),
        Task.input_manifest["scope_key"].astext.in_(tuple(map(str, segments))),
        blocks_text_closeout(),
    )
    # 长期模式 ASR 提交与校对建单之间也可能触发扫描。只对同场、已授权、
    # 有成功真实 ASR 证据且还没有对应校对任务的原稿等待；不挂起历史单场试用。
    if (
        not account_mode
        or not uncorrected
        or await authorized_session(db, content, "correction") != session
    ):
        return bool(await db.scalar(pending.limit(1)))
    correction = aliased(Task)
    result = Task.result_manifest
    scheduled = select(correction.id).where(
        correction.content_id == content,
        correction.kind == "live_segment.correct",
        correction.input_manifest["semantic_inputs"]["raw_version_id"].astext
        == result["raw_version_id"].astext,
    )
    unscheduled = select(Task.id).where(
        Task.content_id == content,
        Task.kind == "live_segment.asr",
        Task.state == "SUCCESS",
        result.contains({"simulated": False}),
        tuple_(
            result["segment_id"].astext,
            result["raw_version_id"].astext,
            result["anchor_id"].astext,
        ).in_(uncorrected),
        ~scheduled.exists(),
    )
    # 在同一读快照中检查已建单和待建单，避免两次查询之间刚好创建校对任务。
    return bool(await db.scalar(select(pending.exists() | unscheduled.exists())))


async def next_window(
    db: AsyncSession,
    session_id: UUID,
    *,
    limit: int = MAX_WINDOW_ANCHORS,
    simulated: bool = True,
    account_mode: bool = False,
) -> LiveWindow | None:
    """以已发布主题的引用为准，合并同一分部的相邻分片，直播中累计 3～5 分钟再更新。"""
    if not 1 <= limit <= MAX_WINDOW_ANCHORS:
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
        select(
            s.part_no,
            s.sequence_no,
            s.start_ms,
            s.end_ms,
            a.id,
            s.id.label("segment_id"),
            a.source_version_id,
            s.corrected_document_id,
        )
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
            # 空识别保留原始证据，但不能充当 PT-003 引用，也不能连接静音两侧。
            # 已引用锚点保留在完整序列中，仅由宿主排除出付费窗口。
            a.quote_text.regexp_match("[^[:space:]]"),
        )
        .order_by(s.part_no, s.sequence_no, a.id)
    )
    rows = (await db.execute(query)).all()
    candidates = unused_window_candidates(
        [
            WindowCandidate(row.id, row.part_no, row.sequence_no, row.start_ms, row.end_ms)
            for row in rows
        ],
        used,
    )
    state = await db.scalar(select(LiveSession.state).where(LiveSession.id == session_id))
    selected = select_live_window(
        candidates,
        limit=limit,
        closing=state in ("FINALIZING", "CLOSED"),
    )
    if selected is None:
        return None
    ids, end = selected
    chosen = set(ids)
    window = [row for row in rows if row.id in chosen]
    first = window[0]
    if any(
        g.start_ms < end
        and (g.end_ms is None or g.end_ms > first.start_ms)
        and (g.end_ms is None or g.end_ms - g.start_ms > MAX_BRIDGEABLE_GAP_MS)
        for g in await audio_gaps(db, session_id)
    ):
        return None
    if not simulated and await _pending_inputs(
        db,
        content,
        session_id,
        tuple(row.segment_id for row in window),
        tuple(
            (str(row.segment_id), str(row.source_version_id), str(row.id))
            for row in window
            if row.corrected_document_id is None
        ),
        account_mode=account_mode,
    ):
        return None
    inputs = await read_inputs(db, content, chosen)
    return LiveWindow(session_id, content, fence, base, ids, inputs.corrected, inputs.entity_hash)
