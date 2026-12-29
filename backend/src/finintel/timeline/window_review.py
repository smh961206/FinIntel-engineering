"""只读取首轮已结算的时间轴请求。修复轮、迟到的全场缺口不能代表原始窗口。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import StrictJSONError
from finintel.ai.models import PromptEnvelope, PromptRequestSnapshot, RunMode
from finintel.ai.resources import canonical_sha256
from finintel.ai.strict_json import parse_strict_json
from finintel.db.models import UsageLedger, UsageReservation


def decode_window(value: object, expected: str) -> PromptEnvelope:
    """双重摘要必须同时成立，历史系统消息永远不作为新指令执行。"""
    try:
        snapshot = PromptRequestSnapshot.model_validate(value)
        messages = snapshot.messages
        if [message.role for message in messages] != [
            "system",
            "system",
            "user",
        ] or canonical_sha256(
            [m.model_dump(mode="json") for m in messages]
        ) != snapshot.messages_hash:
            raise ValueError
        _, sep, data = messages[-1].content.partition("\n")
        if not sep:
            raise ValueError
        window = PromptEnvelope.model_validate(parse_strict_json(data))
        if (
            window.task_code != "PT-003"
            or window.mode != RunMode.PIPELINE
            or not window.anchors
            or len({a.ref for a in window.anchors}) != len(window.anchors)
            or canonical_sha256(window.model_dump(mode="json")) != expected
        ):
            raise ValueError
        return window
    except (ValueError, StrictJSONError, RecursionError) as error:
        raise ValueError("时间轴原始请求快照无法核验") from error


async def settled_window(db: AsyncSession, run_id: UUID, expected: str) -> PromptEnvelope | None:
    rows = (
        await db.execute(
            select(
                UsageReservation.request_key,
                UsageReservation.prompt_snapshot,
                UsageReservation.state,
                UsageLedger.id,
            )
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(UsageReservation.agent_run_id == run_id)
        )
    ).all()
    if not rows:
        return None  # 无快照的早期记录仍须走旧版重建与精确摘要校验。
    if any(row.state != "settled" or row.id is None for row in rows):
        raise ValueError("时间轴历史调用未完整结清")
    first = [row for row in rows if row.request_key == f"{run_id}:chat:1"]
    if len(first) != 1:
        raise ValueError("缺少唯一的时间轴首轮调用")
    if first[0].prompt_snapshot is None:
        return None
    return decode_window(first[0].prompt_snapshot, expected)


def check_window_sources(original: PromptEnvelope, current: PromptEnvelope) -> None:
    """原文、采用稿、实体及历史基线均不得换版，水位和缺口按发送时冻结值。"""
    if (
        original.anchors != current.anchors
        or original.entities != current.entities
        or any(
            original.payload.get(k) != current.payload.get(k)
            for k in ("new_segments", "base_version_ref", "current_entries")
        )
    ):
        raise ValueError("历史窗口的原文、采用稿、实体或基线已变化")
