"""仅限核准的已关场记录。调用方提供受控事务，预览无写入，提交须复核版本。"""

from hashlib import sha256
from uuid import UUID

from finintel.db.models import DocumentVersion, LiveSession, TimelineEntry
from finintel.live_policy import authorized_session
from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING
from finintel.timeline.audio_gaps import _REPAIR_SESSION
from finintel.timeline.excerpt_repair import excerpt_title, update_excerpts
from finintel.timeline.final_store import current, current_timeline
from finintel.timeline.persistence import _baseline
from finintel.timeline.summary_view import require_readable, summary_view
from finintel.timeline.transcript_final import ReplayReport, ready_coverage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def check(ok: bool) -> None:
    if not ok:
        raise ValueError("不符合单条摘录修复条件")


async def snapshot(db: AsyncSession, head: DocumentVersion) -> list[tuple[object, ...]]:
    cols = (
        TimelineEntry.entry_key,
        TimelineEntry.position,
        TimelineEntry.part_no,
        TimelineEntry.start_ms,
        TimelineEntry.end_ms,
        TimelineEntry.anchor_id,
        TimelineEntry.summary,
        TimelineEntry.state,
        TimelineEntry.heading,
    )
    rows = await db.execute(
        select(*cols)
        .where(TimelineEntry.timeline_version_id == head.id)
        .order_by(TimelineEntry.position)
    )
    return [tuple(row) for row in rows]


def validate_change(
    before: list[tuple[object, ...]], after: list[tuple[object, ...]], title: str
) -> None:
    check(len(before) == len(after) == 32)
    check(before[16][1] == 16 and before[16][-1] == LIVE_EXCERPT_HEADING)
    check(sum(row[-1] == LIVE_EXCERPT_HEADING for row in before) == 1)
    check(after == [*before[:16], (*before[16][:-1], title), *before[17:]])


async def repair(db: AsyncSession, session: UUID, proof: str | None = None) -> str:
    check(sha256(str(session).encode("ascii")).hexdigest() == _REPAIR_SESSION)
    write = proof is not None
    live = await db.get(LiveSession, session, with_for_update=write)
    if live is None or live.state != "CLOSED" or live.ended_at is None:
        raise ValueError("场次不符")
    content = live.content_id
    check(await authorized_session(db, content, "timeline") == session)
    check(await authorized_session(db, content, "summary") == session)
    coverage = await ready_coverage(db, session, lock=write)
    _, saved = await current(db, session, content, lock=write)
    head = await current_timeline(db, content, lock=write)
    if not saved or not head:
        raise ValueError("版本缺失")
    check(saved.payload.get("simulated") is False and bool(saved.body))
    report = ReplayReport.model_validate(
        {k: saved.payload[k] for k in ReplayReport.model_fields}
    )
    check(report.input_hash == saved.input_hash and report.coverage == coverage)
    check(len(coverage.lines) == 339 and len(report.chapters) == 3)
    require_readable(
        summary_view(report, session_id=session, content_id=content).model_copy(
            update={"simulated": False}
        )
    )
    check(head.revision == 24 and head.origin == "system")
    check(
        head.schema_version == "timeline-live-v1"
        and head.payload.get("simulated") is False
    )
    entries = await _baseline(db, head)
    check(len(entries) == 32)
    item = entries[16]
    check(item.state == "closed" and len(item.anchors) == 1)
    line = next(x for x in coverage.lines if x.anchor_id == item.anchors[0])
    check(len("".join(line.text.split())) == 2)
    title = excerpt_title(item, report)
    if not title or title != f"{EXTRACTED_PREFIX}「{line.text.strip()}」":
        raise ValueError("非完整短引文")
    before = await snapshot(db, head)
    check(len(before) == 32 and before[16][0] == item.key)
    check(before[16][3:5] == (1759680, 1765834))
    check(sum(row[-1] == LIVE_EXCERPT_HEADING for row in before) == 1)
    identity = f"{head.id}:{saved.id}:{report.input_hash}:{item.key}:{title}"
    token = sha256(identity.encode()).hexdigest()
    if not write:
        return token
    check(token == proof)
    new_id = await update_excerpts(db, report)
    updated = await current_timeline(db, content, lock=True)
    if not updated or not new_id or updated.id != new_id:
        raise ValueError("未生成预期子版本")
    check(updated.parent_version_id == head.id and updated.revision == 25)
    validate_change(before, await snapshot(db, updated), title)
    for field in (
        "entry_anchors",
        "missing_ranges",
        "corrected_versions",
        "anchor_entity_hashes",
    ):
        check(head.payload[field] == updated.payload[field])
    _, again = await current(db, session, content, lock=True)
    check(again is not None and again.id == saved.id)
    return token
