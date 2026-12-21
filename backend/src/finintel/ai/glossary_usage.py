"""PT-025 实际发送的词条摘要及按真实结算请求去重的统计。"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentRequest
from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Content, UsageLedger, UsageReservation


async def glossary_snapshot(db: AsyncSession, request: AgentRequest) -> dict[str, list[str]]:
    if request.task_code != "PT-025" or request.correction_content_cap is None:
        return {}
    envelope = request.envelope
    snapshot = {}
    if envelope.glossary:
        snapshot["global"] = sorted({canonical_sha256(item["term"]) for item in envelope.glossary})
    personal = envelope.creator_context.get("terms")
    if personal:
        content_id = request.correction_content_cap[0]
        owner = (await db.scalars(select(Content.creator_id).where(Content.id == content_id))).one()
        snapshot[str(owner)] = sorted({canonical_sha256(term) for term in personal})
    return snapshot


async def glossary_counts(
    db: AsyncSession, owner: UUID | None, terms: Iterable[str]
) -> dict[str, int]:
    names = {canonical_sha256(term): term for term in terms}
    if not names:
        return {}
    scope = str(owner) if owner else "global"
    hashes = AgentRun.input_manifest["glossary_hashes"][scope]
    entries = func.jsonb_array_elements_text(hashes).table_valued("value").lateral()
    rows = await db.execute(
        select(entries.c.value, func.count(UsageReservation.id.distinct()))
        .select_from(AgentRun)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .join(entries, true())
        .where(
            AgentRun.agent_kind == "PT-025",
            UsageReservation.tool_call_id.is_(None),
            UsageReservation.state == "settled",
            UsageLedger.usage.contains({"simulated": False, "real_supplier_spend": True}),
        )
        .group_by(entries.c.value)
    )
    totals = {digest: count for digest, count in rows}
    return {term: totals.get(digest, 0) for digest, term in names.items()}
