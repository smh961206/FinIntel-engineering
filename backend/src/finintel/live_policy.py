"""直播五阶段统一准入，保留升级前已授权场次的处理范围。"""

from datetime import timedelta
from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import DateTime, Select, Text, and_, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import (
    Content,
    Creator,
    LiveSession,
    PlatformAccount,
    Setting,
    Task,
)
from finintel.recording.retirement import session_processing_blocked

type Stage = Literal["asr", "correction", "reading", "timeline", "summary"]
GLOBAL_KEY = "live.ai.global.v1"
CREATOR_PREFIX = "live.ai.creator.v1."
STAGES: dict[str, Stage] = {
    "live_segment.asr": "asr",
    "live_segment.correct": "correction",
    "transcript.reading_layout": "reading",
    "live.topics": "timeline",
    "live.summary": "summary",
}
LIVE_REVIEW_KINDS = {
    "PT-003": "prompt.test.topics",
    "PT-010": "prompt.test.summary",
    "PT-027": "prompt.test.partial_report",
    "PT-025": "prompt.test.correction",
    "PT-026": "prompt.test.reading",
}
LIVE_TASK_KINDS = frozenset(
    {
        *STAGES,
        *LIVE_REVIEW_KINDS.values(),
        "live_segment.classify_entities",
        "live.analysis",
        "timeline.delta",
        "live.partial_report",
        "live.partial_report.index",
    }
)


STANDARD_KEY = "live.ai.standard.v1"


async def enable_standard_processing(db: AsyncSession) -> None:
    await db.execute(
        insert(Setting)
        .values(key=STANDARD_KEY, value={"version": 1}, updated_at=func.clock_timestamp())
        .on_conflict_do_nothing(index_elements=[Setting.key])
    )


SUMMARY_PREFIX = "live.ai.summary-recovery.v1."
RECOVERY_PREFIX = "live.ai.backlog.v1."


def monitoring_or_recovery(*, summary: bool = False) -> ColumnElement[bool]:
    """监控开启，或已开始处理的关场/中断场次继续收尾；历史补算授权仍兼容。"""
    grant = aliased(Setting)
    started = (
        select(Task.id)
        .where(
            Task.content_id == LiveSession.content_id,
            Task.kind == "live_segment.asr",
        )
        .correlate(LiveSession)
        .exists()
    )
    closed = and_(
        LiveSession.state.in_(("CLOSED", "INTERRUPTED", "FINALIZING")),
        LiveSession.ended_at.is_not(None),
        started,
    )
    return or_(
        PlatformAccount.live_enabled,
        closed,
        and_(
            LiveSession.state == "CLOSED",
            LiveSession.platform_state == "OFFLINE",
            LiveSession.ended_at.is_not(None),
            select(grant.id)
            .where(
                grant.key
                == (SUMMARY_PREFIX if summary else RECOVERY_PREFIX) + cast(LiveSession.id, Text),
                grant.updated_at >= LiveSession.ended_at,
                grant.updated_at <= func.clock_timestamp(),
                grant.updated_at > func.now() - timedelta(days=1),
                grant.value
                == func.jsonb_build_object(
                    "account",
                    cast(PlatformAccount.id, Text),
                    "revision",
                    PlatformAccount.room_binding_revision,
                    "content",
                    cast(LiveSession.content_id, Text),
                ),
            )
            .correlate(LiveSession, PlatformAccount)
            .exists(),
        ),
    )


# 只缓存五种不可变 SQL 结构。授权、当前时钟、删除证据始终在库内按本次快照求值。
@lru_cache(maxsize=5)
def _eligible(stage: Stage) -> Select[UUID]:
    """扫描、单场核验和预留共用筛选条件，先排除未授权历史场次再分页。"""
    local = aliased(Setting)
    custom = local.value["settings"].astext.is_not(None)
    start = cast(Setting.value["since"][stage].astext, DateTime(timezone=True))
    # 上次切回继承之后如果全局重新启用，不能用博主原有起点回溯旧场次。
    since = case(
        (
            start <= local.updated_at,
            cast(local.value["since"][stage].astext, DateTime(timezone=True)),
        ),
        else_=start,
    )
    # 首次运行后的场次（含切换时仍在播的场次）统一开启。旧授权仅用于延续历史任务。
    cutoff = (
        select(Setting.updated_at)
        .where(Setting.key == STANDARD_KEY)
        .scalar_subquery()
        .correlate(None)
    )
    return (
        select(LiveSession.id)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .join(Content, Content.id == LiveSession.content_id)
        .outerjoin(local, local.key == CREATOR_PREFIX + cast(Creator.id, Text))
        .outerjoin(Setting, Setting.key == case((custom, local.key), else_=GLOBAL_KEY))
        .where(
            Creator.active,
            Creator.archived_at.is_(None),
            PlatformAccount.archived_at.is_(None),
            LiveSession.creator_id == Creator.id,
            Content.creator_id == Creator.id,
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            PlatformAccount.room_binding_state == "VERIFIED",
            ~session_processing_blocked(),
            monitoring_or_recovery(summary=stage == "summary"),
            LiveSession.room_id
            == case(
                (PlatformAccount.platform == "douyin", PlatformAccount.web_rid),
                else_=PlatformAccount.room_id,
            ),
            or_(
                LiveSession.ended_at.is_(None),
                LiveSession.ended_at >= cutoff,
                and_(
                    Setting.value["settings"][stage].as_boolean().is_(True),
                    LiveSession.created_at >= since,
                ),
            ),
        )
    )


async def authorized_session(db: AsyncSession, content_id: UUID, stage: Stage) -> UUID | None:
    row = (
        await db.execute(_eligible(stage).where(LiveSession.content_id == content_id))
    ).one_or_none()
    return row[0] if row else None


async def eligible_page(
    db: AsyncSession, stage: Stage, after: UUID | None
) -> tuple[list[UUID], UUID | None]:
    query = _eligible(stage).with_only_columns(LiveSession.id)
    active = (await db.scalars(query.where(LiveSession.ended_at.is_(None)))).all()
    closed = query.where(LiveSession.ended_at.is_not(None))
    if after:
        closed = closed.where(LiveSession.id > after)
    rows = (await db.scalars(closed.order_by(LiveSession.id).limit(4))).all()
    return list(dict.fromkeys((*active, *rows))), rows[-1] if len(rows) == 4 else None


class Admission(BaseModel):
    creator_id: UUID
    source: Literal["standard"] = "standard"
    stage: Stage
    unlimited: Literal[True] = True


async def check_creator_access(db: AsyncSession, content_id: UUID, kind: str) -> str | Admission:
    stage = STAGES[kind]
    creator = await db.scalar(
        _eligible(stage)
        .with_only_columns(LiveSession.creator_id)
        .where(LiveSession.content_id == content_id)
    )
    if creator is None:
        return "creator_ai_disabled"
    return Admission(creator_id=creator, stage=stage)
