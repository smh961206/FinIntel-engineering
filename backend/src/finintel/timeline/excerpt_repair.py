"""从本场冻结采用稿及已验证分章补全失败的实时标题，不再外呼。"""

import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Document, RecordingRun, TimelineEntry
from finintel.summary_focus import TOPICS
from finintel.summary_numbers import numbers
from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING

from .delta import Batch, Entry
from .final_store import current_timeline
from .heading import MAX_TIMELINE_HEADING_CHARS
from .persistence import _baseline, publish
from .revision import read_inputs
from .transcript_final import ReplayReport

_KEYWORD = re.compile("|".join(TOPICS.values()), re.I)


def excerpt_title(entry: Entry, report: ReplayReport) -> str | None:
    """仅复用引用完整落在本条的小节标题，否则从本条采用稿提取原词。"""
    if entry.heading != LIVE_EXCERPT_HEADING or entry.state != "closed" or not entry.anchors:
        return None
    refs = set(map(str, entry.anchors))
    lines = {str(line.anchor_id): line.text for line in report.coverage.lines}
    if not refs <= lines.keys():
        return None
    for chapter in report.chapters:
        for section in chapter.get("sections", ()):
            cited = set(section["anchor_refs"])
            raw_title = section.get("heading")
            if not isinstance(raw_title, str):
                continue
            title = raw_title.strip()
            if (
                cited == refs
                and title != LIVE_EXCERPT_HEADING
                and 2 <= len(title) <= MAX_TIMELINE_HEADING_CHARS
                and "逐字稿" not in title
                and not numbers(title) - set().union(*(numbers(lines[r]) for r in refs))
            ):
                return title
    text = "\n".join(lines[str(key)] for key in entry.anchors)
    terms = list(dict.fromkeys(m.group() for m in _KEYWORD.finditer(text)))
    limit = MAX_TIMELINE_HEADING_CHARS - len(EXTRACTED_PREFIX)
    usable = [t for t in terms if len(t) <= limit and not numbers(t)]
    if usable:
        pair = "、".join(usable[:2])
        return EXTRACTED_PREFIX + (pair if len(pair) <= limit else usable[0])
    # 无明确词表命中时，使用完整的短分句原话，禁止截断数字或跨句拼接。
    clauses = [
        part
        for value in re.split(r"[，。！？；\n]", text)
        if 4 <= len(part := value.strip()) <= limit - 2
        and re.search(r"[一-龥]{3}", part)
        and not numbers(part)
    ]
    if clauses:
        return f"{EXTRACTED_PREFIX}「{max(clauses, key=len)}」"
    # 对极短发言保留完整原话，避免给单字强加主题、截断数字或拼接不同发言。
    phrase = text.strip()
    if (
        len(refs) == len(entry.anchors) == 1
        and 0 < len(phrase) <= limit - 2
        and phrase.isprintable()
        and re.search(r"[一-龥]", phrase)
        and not any(ch in phrase for ch in "「」")
        and not numbers(phrase)
    ):
        return f"{EXTRACTED_PREFIX}「{phrase}」"
    return None


async def update_excerpts(db: AsyncSession, report: ReplayReport) -> UUID | None:
    """只更新已有机器占位，保留每条的键、原文、边界和锚点。"""
    coverage = report.coverage
    head = await current_timeline(db, coverage.content_id, lock=True)
    if (
        not head
        or head.origin not in ("ai", "system")
        or head.schema_version != "timeline-live-v1"
        or head.payload.get("simulated") is not False
    ):
        return None
    operations: list[dict[str, Any]] = []
    ids: dict[UUID, None] = {}
    for row in await _baseline(db, head):
        title = excerpt_title(row, report)
        if title:
            ids.update(dict.fromkeys(row.anchors))
            operations.append(
                {
                    "op": "UPDATE",
                    "entry_ref": str(row.key),
                    "entry": {
                        "state": "closed",
                        "heading": title,
                        "summary": row.summary,
                        "anchor_refs": list(map(str, row.anchors)),
                    },
                }
            )
    if not operations:
        return None
    fence = await db.scalar(
        select(RecordingRun.fence)
        .where(RecordingRun.session_id == coverage.session_id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if not fence:
        return None
    inputs = await read_inputs(db, coverage.content_id, set(ids))
    corrected = head.payload.get("corrected_versions", {})
    hashes = head.payload.get("anchor_entity_hashes", {})
    frozen = {line.anchor_id: line.corrected_version_id for line in coverage.lines}
    for ref in ids:
        expected = str(inputs.corrected[ref]) if ref in inputs.corrected else None
        if (
            str(ref) not in hashes
            or inputs.corrected.get(ref) != frozen[ref]
            or corrected.get(str(ref)) != expected
            or hashes.get(str(ref)) != inputs.anchor_hashes[ref]
        ):
            return None
    batch = Batch(
        session_id=coverage.session_id,
        fence=fence,
        anchor_ids=tuple(ids),
        corrected=inputs.corrected,
        entity_hash=inputs.entity_hash,
        delta={
            "base_version_ref": str(head.id),
            "operations": operations,
            "continuity_notes": ["关场仅按同引用分章或原话提取摘录标题，未重跑主题分析"],
        },
    )
    return await publish(db, batch, coverage.content_id, simulated=False)


async def has_excerpts(db: AsyncSession, content: UUID) -> bool:
    pending = (
        select(TimelineEntry.entry_key)
        .join(Document, Document.current_version_id == TimelineEntry.timeline_version_id)
        .where(
            Document.content_id == content,
            Document.kind == "timeline",
            Document.state == "active",
            TimelineEntry.heading == LIVE_EXCERPT_HEADING,
            TimelineEntry.state == "closed",
        )
    )
    return (await db.scalar(select(pending.exists()))) is True
