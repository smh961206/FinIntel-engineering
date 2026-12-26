"""从本场已发布的分片和基准版本装配 PT-003。区分离线回放与单场授权。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import case, func, select

from finintel.ai.models import (
    AgentLimits,
    AgentRequest,
    ApprovalSet,
    MissingRange,
    PromptAnchor,
    PromptEnvelope,
    RunMode,
)
from finintel.ai.providers import FakeProvider
from finintel.ai.runtime import AgentRuntime
from finintel.db.models import (
    Document,
    DocumentVersion,
    SourceAnchor,
    TimelineEntry,
    TranscriptSegment,
)
from finintel.runtime.worker import ExecutionContext

from .audio_gaps import audio_gaps
from .delta import Batch, Gap
from .persistence import _evidence, active_session_content
from .revision import WINDOW_SIZE, covers, covers_entries, read_inputs


async def prepare(
    runtime: AgentRuntime, context: ExecutionContext, batch: Batch, *, simulated: bool = True
) -> AgentRequest:
    registration = runtime.providers.registration_for_role("fast")
    if simulated and (
        type(registration.provider) is not FakeProvider or registration.provider_name != "fake"
    ):
        raise ValueError("未启用真实时间轴生成")
    task = await context.runtime.get_task(context.claim.task_id)
    content = task.task.content_id
    if content is None:
        raise ValueError("缺少内容")
    return await window_request(runtime, content, batch, simulated=simulated)


async def window_request(
    runtime: AgentRuntime, content: UUID, batch: Batch, *, simulated: bool, historical: bool = False
) -> AgentRequest:
    base = batch.delta["base_version_ref"]
    versions: set[UUID] = set()
    current = []
    late_ranges = []
    offline_revision = False
    gaps = [MissingRange.model_validate(g.model_dump()) for g in batch.missing_ranges]
    async with runtime.database.session() as db:
        if await db.scalar(active_session_content(batch.session_id)) != content:
            raise ValueError("会话不匹配")
        document = await db.scalar(
            select(Document).where(Document.kind == "timeline", Document.content_id == content)
        )
        if document and document.state != "active":
            raise ValueError("时间轴已归档或不可用")
        head = document.current_version_id if document else None
        if historical:
            head = UUID(base) if base else None
        if base != (str(head) if head else None):
            raise ValueError("时间轴基线已变化")
        evidence = await _evidence(db, content, set(batch.anchor_ids))
        if head:
            versions.add(head)
            baseline = await db.get(DocumentVersion, head)
            if (
                not baseline
                or document is None
                or baseline.document_id != document.id
                or baseline.origin == "human"
                or baseline.schema_version
                != ("timeline-offline-v1" if simulated else "timeline-live-v1")
            ):
                raise ValueError("不能自动更新人工或不兼容时间轴")
            for raw in baseline.payload["missing_ranges"]:
                prior = Gap.model_validate(raw)
                item = MissingRange.model_validate(raw)
                if item not in gaps:
                    if covers(prior, list(evidence.values())):
                        late_ranges.append(raw)
                    else:
                        gaps.append(item)
            order = [TimelineEntry.position.desc()]
            if late_ranges:
                # 局部修订优先提供回填区间附近的主题，避免只看到最新一页。
                order.insert(0, func.abs(TimelineEntry.start_ms - late_ranges[0]["start_ms"]).asc())

            # 历史主题校对可能远早于最近五条，优先装配受影响的既有主题。
            refs = {str(key) for key in batch.anchor_ids}
            affected = [
                UUID(key)
                for key, anchors in baseline.payload["entry_anchors"].items()
                if refs.intersection(anchors)
            ]
            if len(affected) > WINDOW_SIZE:
                raise ValueError("受影响主题超过单次窗口，请重新分批")
            if affected:
                # 离线校对复用既有锚点。与触发器共用覆盖校验，只能定点修订。
                offline_revision = simulated and covers_entries(
                    batch, baseline.payload["entry_anchors"]
                )
                order.insert(0, case((TimelineEntry.entry_key.in_(affected), 0), else_=1).asc())
            entries = await db.scalars(
                select(TimelineEntry)
                .where(TimelineEntry.timeline_version_id == head)
                .order_by(*order)
                .limit(WINDOW_SIZE)
            )
            current = [
                {
                    "entry_ref": str(e.entry_key),
                    "heading": e.heading,
                    "summary": e.summary,
                    "state": e.state,
                    "start_ms": e.start_ms,
                    "end_ms": e.end_ms,
                }
                for e in sorted(entries, key=lambda e: e.position)
            ]

        versions.update(item.version_id for item in evidence.values())
        inputs = await read_inputs(db, content, set(batch.anchor_ids))
        inputs.check(batch)
        versions.update(inputs.corrected.values())
        anchors = tuple(
            PromptAnchor(
                ref=str(a.id),
                text=a.quote_text,
                location={"part_no": a.part_no, "start_ms": a.start_ms, "end_ms": a.end_ms},
            )
            for a in await db.scalars(
                select(SourceAnchor)
                .where(SourceAnchor.id.in_(batch.anchor_ids))
                .order_by(SourceAnchor.start_ms, SourceAnchor.id)
            )
        )
        for gap in await audio_gaps(db, batch.session_id):
            if gap.end_ms is not None:
                item = MissingRange(start_ms=gap.start_ms, end_ms=gap.end_ms, reason=gap.reason)
                if item not in gaps:
                    gaps.append(item)
        # 序号从零开始。首个不连续位置之前的数量为连续水位。
        seq = TranscriptSegment.sequence_no
        numbered = (
            select(seq, (func.row_number().over(order_by=seq) - 1).label("idx"))
            .where(TranscriptSegment.content_id == content, TranscriptSegment.part_no == 1)
            .subquery()
        )
        watermark = await db.scalar(
            select(
                func.coalesce(
                    func.min(numbered.c.idx).filter(numbered.c.sequence_no != numbered.c.idx),
                    func.count(),
                )
            ).select_from(numbered)
        )
    contiguous = any(
        e["end_ms"] == anchors[0].location["start_ms"] and e["state"] == "open" for e in current
    )
    allowed = ["APPEND", "CLOSE"]
    if offline_revision:
        allowed = ["UPDATE"]
    elif contiguous or late_ranges:
        allowed.extend(["UPDATE", "EXTEND"])
    envelope = PromptEnvelope(
        task_code="PT-003",
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        anchors=anchors,
        entities=inputs.entities,
        missing_ranges=tuple(gaps),
        payload={
            "base_version_ref": base,
            "allowed_operations": allowed,
            "requirements": (
                '最外层必须是 {"decision":"final","output":{...}}。'
                "output 仅含 base_version_ref、operations、continuity_notes。摘要控制在80字内。"
                "仅生成主题。严格限制为 allowed_operations，禁止 ADD_CLAIM、预测及核验提案。"
                "所有新段的 anchor_refs 必须各引用一次，base_version_ref 原样返回。"
                "同一新锚点禁止同时用于 EXTEND 和 APPEND。"
                "同一主题的连续新段可在一个 APPEND 中一起引用，仅可延伸相邻的 open 主题。"
                "不连续的片段必须 APPEND 独立主题，不连接历史。禁止用 local_key 作 entry_ref。"
                "只概括原文，不推断证券代码、价格单位或建议。"
            ),
            "current_entries": current,
            "watermark": watermark,
            "late_ranges": late_ranges,
            "new_segments": [
                {
                    "anchor_refs": [a.ref],
                    **a.location,
                    "text": inputs.text.get(UUID(a.ref), a.text),
                    "corrected_version_ref": str(inputs.corrected[UUID(a.ref)])
                    if UUID(a.ref) in inputs.corrected
                    else None,
                }
                for a in anchors
            ],
        },
    )
    return AgentRequest(
        task_code="PT-003",
        mode=RunMode.PIPELINE,
        model_role="fast",
        envelope=envelope,
        limits=AgentLimits(max_rounds=2),
        base_version_ref=base,
        input_version_ids=tuple(sorted(versions)),
        approvals=ApprovalSet(
            task_allowed_tools=frozenset(),
            user_authorized_tools=frozenset(),
            provider_capabilities=frozenset(),
        ),
        fake_chat_outputs=({"decision": "final", "output": batch.delta},) if simulated else (),
    )
