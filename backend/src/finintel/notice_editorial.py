"""直播阅读文案巡检。只在登录后查看详情时从仍可见的当前版本取原文。"""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Nullable, Select, Text, cast, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.base import JsonObject
from finintel.db.models import (
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    NoticeObservation,
    PlatformAccount,
    Report,
    TimelineEntry,
)
from finintel.editorial_quality import inspect_copy
from finintel.history import visible
from finintel.notices import Signal
from finintel.timeline.summary_view import published_summary
from finintel.timeline.transcript_final import WORKFLOW

START = "editorial.start.v1"
PREFIX = "editorial:"
# 检测规则或定位格式变化时递增。仅对仍有问题的文档复查，不补扫已结历史。
RULE_REVISION = 1
BATCH_SIZE = 8
DETAIL_LIMIT = 20
LABELS = {
    "window": "处理术语",
    "speaker": "博主称谓",
    "checklist": "无关缺项清单",
    "repeat": "内容重复",
}


class EditorialIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: str
    reasons: list[str] = Field(min_length=1)
    heading: str
    text: str


@dataclass(frozen=True)
class Block:
    location: str
    heading: str
    text: str
    inherited: bool = False


def _clock(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def _heads() -> Select[UUID, UUID, UUID, UUID, str, str, NoticeObservation | None]:
    # 这里只读当前版本标识、可见性和小型巡检快照。不要反复读取逐字稿或正文。
    # 与 timeline.final_store.current 的正式报告绑定一致，排除孤立文档和其他报告。
    published = select(Report.id).where(
        Report.document_id == Document.id,
        Report.content_id == Content.id,
        Report.kind == "live_transcript",
        Report.report_key == literal(f"{WORKFLOW}:") + cast(LiveSession.id, Text),
    )
    return (
        select(
            Document.id,
            DocumentVersion.id,
            LiveSession.id,
            Content.id,
            PlatformAccount.platform,
            Document.kind,
            Nullable(NoticeObservation),
        )
        .select_from(Document)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .join(Content, Content.id == Document.content_id)
        .join(LiveSession, LiveSession.content_id == Content.id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(
            NoticeObservation, NoticeObservation.key == literal(PREFIX) + cast(Document.id, Text)
        )
        .where(
            Document.state == "active",
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            visible("live", LiveSession.id),
            DocumentVersion.origin.in_(("ai", "system")),
            or_(
                (Document.kind == "timeline")
                & (DocumentVersion.schema_version == "timeline-live-v1"),
                (Document.kind == "report")
                & (DocumentVersion.origin == "ai")
                & (DocumentVersion.schema_version == WORKFLOW)
                & published.exists(),
            ),
        )
    )


async def _blocks(
    db: AsyncSession,
    doc: UUID,
    version: UUID,
    session: UUID,
    content: UUID,
    kind: str,
    start: datetime,
) -> list[Block]:
    if kind == "timeline":
        simulated = await db.scalar(
            select(DocumentVersion.payload["simulated"]).where(DocumentVersion.id == version)
        )
        if simulated is not False:
            return []
        # 新版时间轴会复制已有条目。启用前已有且未改写的条目只用于比较相邻重复。
        baseline = (
            select(DocumentVersion.id)
            .where(DocumentVersion.document_id == doc, DocumentVersion.created_at < start)
            .order_by(DocumentVersion.revision.desc())
            .limit(1)
            .scalar_subquery()
        )
        prior = aliased(TimelineEntry)
        rows = await db.execute(
            select(
                TimelineEntry.position,
                TimelineEntry.start_ms,
                TimelineEntry.heading,
                TimelineEntry.summary,
                prior.id.is_not(None),
            )
            .outerjoin(
                prior,
                (prior.timeline_version_id == baseline)
                & (prior.entry_key == TimelineEntry.entry_key)
                & (prior.heading == TimelineEntry.heading)
                & (prior.summary == TimelineEntry.summary),
            )
            .where(TimelineEntry.timeline_version_id == version)
            .order_by(TimelineEntry.position)
        )
        return [
            Block(
                f"时间轴第 {pos + 1} 条" + (f" · 场次偏移 {_clock(ms)}" if ms is not None else ""),
                heading,
                text,
                inherited,
            )
            for pos, ms, heading, text, inherited in rows
        ]

    # 只取已发布的阅读投影，不传输整场覆盖快照、分章中间结果和底稿。
    data = DocumentVersion.payload
    simulated, projection, task = (
        await db.execute(
            select(data["simulated"], data["view"], data["task_id"]).where(
                DocumentVersion.id == version
            )
        )
    ).one()
    if (
        simulated is not False
        or not isinstance(projection, dict)
        or projection.get("simulated") is not False
    ):
        return []
    try:
        view = published_summary({"view": projection, "task_id": task})
    except ValueError:
        # 不把投影损坏的报告当成正文，更不能回退读取混有原文、限制说明的 body。
        return []
    if (view.session_id, view.content_id) != (session, content):
        return []
    times = {line.anchor_id: line.start_ms for line in view.citations}
    result = [Block("总结标题", view.title, "")]
    for index, section in enumerate((view.brief, *view.sections)):
        label = f"总结第 {index} 节" if index else "总结摘要"
        offset = min((times[a] for a in section.anchor_ids if a in times), default=None)
        if offset is not None:
            label += f" · 引用场次偏移 {_clock(offset)}"
        result.append(Block(label, section.heading, section.text))
    return result


def _issues(blocks: list[Block]) -> list[EditorialIssue]:
    grouped: dict[int, list[str]] = {}
    for index, reason in inspect_copy([(b.heading, b.text) for b in blocks]):
        if not blocks[index].inherited:
            grouped.setdefault(index, []).append(LABELS[reason])
    return [
        EditorialIssue(
            location=blocks[i].location,
            reasons=reasons,
            heading=blocks[i].heading,
            text=blocks[i].text,
        )
        for i, reasons in grouped.items()
    ]


def _snapshot(version: UUID, issues: list[EditorialIssue], previous: JsonObject) -> JsonObject:
    # 只给发生变化的问题计次。追加正常主题不刷通知，A→B→A 也能更新到正确的摘要。
    data: JsonObject = {"version": str(version), "count": len(issues), "rules": RULE_REVISION}
    if issues:
        digest = sha256()
        for issue in issues:
            digest.update(issue.model_dump_json().encode())
        fingerprint = digest.hexdigest()
        data.update(
            first=issues[0].location,
            reasons=list(dict.fromkeys(r for issue in issues for r in issue.reasons)),
            fingerprint=fingerprint,
            evidence=previous["evidence"]
            if previous.get("fingerprint") == fingerprint
            else sha256(
                f"{version}:{fingerprint}:{previous.get('evidence', '')}".encode()
            ).hexdigest(),
        )
    return data


async def editorial_signals(db: AsyncSession, now: datetime) -> list[Signal]:
    start = await db.get(NoticeObservation, START)
    if start is None:
        # 第一次巡检建立起点，历史核对与新版本提醒分开，避免批量补发。
        db.add(NoticeObservation(key=START, observed_at=now, data={}))
        await db.flush()
        return []

    saved = NoticeObservation.data
    heads = await db.execute(
        _heads()
        .where(
            DocumentVersion.created_at >= start.observed_at,
            or_(
                saved["version"].astext.is_distinct_from(cast(DocumentVersion.id, Text)),
                saved["count"].astext != "0",
            ),
        )
        .order_by(DocumentVersion.created_at, Document.id)
    )
    signals = []
    remaining = BATCH_SIZE
    for doc, version, session, content, platform, kind, cached in heads:
        key = PREFIX + str(doc)
        data = cached.data if cached else {}
        # 仅限制本轮新检查的正文数。未轮到的文档保留上次提醒，不能误报已恢复。
        if remaining and (
            data.get("version") != str(version) or data.get("rules") != RULE_REVISION
        ):
            remaining -= 1
            blocks = await _blocks(db, doc, version, session, content, kind, start.observed_at)
            data = _snapshot(version, _issues(blocks), data)
            if cached:
                cached.data, cached.observed_at = data, now
            else:
                db.add(NoticeObservation(key=key, observed_at=now, data=data))
        if data.get("count"):
            name = "时间轴" if kind == "timeline" else "总结"
            signals.append(
                Signal(
                    key=key,
                    reason="EDITORIAL_TIMELINE" if kind == "timeline" else "EDITORIAL_SUMMARY",
                    title=f"{name}文案待核对",
                    body=(
                        f"场次 #{str(session)[:8]} · {data['first']}。共 {data['count']} 处，"
                        f"涉及{'、'.join(data['reasons'])}。打开详情核对生成原文。"
                    ),
                    severity="warning",
                    target="live",
                    object_id=session,
                    platform=platform,
                    evidence=data["evidence"],
                )
            )
    await db.flush()
    return signals


async def editorial_detail(
    db: AsyncSession, key: str, session: UUID
) -> list[EditorialIssue] | None:
    row = (
        await db.execute(
            _heads().where(
                LiveSession.id == session,
                NoticeObservation.key == key,
                NoticeObservation.data["version"].astext == cast(DocumentVersion.id, Text),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    doc, version, _, content, _, kind, cached = row
    if not cached or not cached.data.get("count"):
        return None
    start = await db.get(NoticeObservation, START)
    if not start:
        return None
    issues = _issues(await _blocks(db, doc, version, session, content, kind, start.observed_at))
    if _snapshot(version, issues, cached.data) != cached.data:
        return None
    return issues[:DETAIL_LIMIT]
