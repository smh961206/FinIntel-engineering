"""ADR-331 单场单步候选。这里只计划，不调度、不改稿、不发送模型请求。"""

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.ai.resources import canonical_sha256
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import Document, DocumentVersion, LiveSession, Task, TranscriptSegment
from finintel.runtime.service import TaskDraft
from finintel.transcription import reading_layout_jobs as layout
from finintel.transcription import real_correction as corr
from finintel.transcription.candidates import Term
from finintel.transcription.correction import _snapshot
from finintel.transcription.pilot import bind_text_pilot
from finintel.transcription.reading_layout import (
    SCHEMA_VERSION,
    WINDOW_SIZE,
    document_id,
    target_lines,
    window_boundaries,
)
from finintel.transcription.reading_query import audio_boundaries

if TYPE_CHECKING:
    from finintel.timeline.analysis import AnalysisHandler


def split_inputs(manifest: dict[str, Any]) -> tuple[dict[str, Any], dict[str, object] | None]:
    inputs = dict(manifest["semantic_inputs"])
    if "quality_batch" not in manifest and "quality_batch" not in inputs:
        return inputs, None
    batch = inputs.pop("quality_batch", None)
    if (
        not isinstance(batch, dict)
        or manifest.get("quality_batch") != batch
        or "manual_live" in manifest
    ):
        raise ValueError("限定重算身份不一致")
    return inputs, batch


async def verify_text(
    db: AsyncSession, batch: dict[str, object], spec: corr.RealCorrection | layout.Window
) -> None:
    from finintel.quality_batch import check_quality_batch

    if isinstance(spec, corr.RealCorrection):
        code = corr.PROMPT
        if str(spec.session_id) != batch.get("session_id"):
            raise ValueError("校对场次不一致")
        base = spec.base_version_id
    else:
        code = layout.PROMPT
        if (
            batch.get("prompt_ids") != list(map(str, spec.prompt_version_ids))
            or spec.fake_output is not None
            or not spec.pilot_hash
        ):
            raise ValueError("限定分段版本不一致")
        doc = await db.get(Document, document_id(spec.content_id, spec.part_no, spec.window))
        base = doc.current_version_id if doc else None
        if doc and (
            doc.state != "active" or doc.content_id != spec.content_id or doc.kind != "transcript"
        ):
            raise ValueError("分段文档不可用")
        if base:
            parent = await db.get(DocumentVersion, base)
            if (
                not parent
                or not doc
                or parent.document_id != doc.id
                or parent.origin == "human"
                or parent.schema_version != SCHEMA_VERSION
            ):
                raise ValueError("分段基线不允许覆盖")
    if batch.get("base_version_id") != (str(base) if base else None):
        raise ValueError("限定重算基线已变化")
    await check_quality_batch(db, batch, code, spec.content_id)


async def _next_correction(
    db: AsyncSession,
    live: LiveSession,
    pilot: CorrectionPilot,
    seed: tuple[Term, ...],
    done: dict[str, str],
) -> TaskDraft | None:
    bound = await bind_text_pilot(db, pilot, None, live.content_id)
    if not bound or bound.session_id != live.id or not await corr._session(db, bound):
        raise ValueError("校对场次未授权")
    prior = aliased(Document)
    seg = TranscriptSegment
    raw = DocumentVersion
    query = (
        select(seg.id, raw.id, prior.current_version_id)
        .select_from(seg)
        .join(Document, Document.id == seg.raw_document_id)
        .join(raw, raw.id == Document.current_version_id)
        .outerjoin(prior, prior.id == seg.corrected_document_id)
        .where(
            seg.content_id == live.content_id,
            Document.content_id == live.content_id,
            Document.kind == "raw_asr",
            raw.body.regexp_match("[^[:space:]]"),
        )
        .order_by(seg.part_no, seg.sequence_no)
    )
    pending: list[tuple[UUID, UUID, UUID | None]] = []
    for key, raw_id, base in await db.execute(query):
        if str(key) in done:
            if done.pop(str(key)) != str(base):
                raise ValueError("已重算的校对结果有新修改")
        elif not pending:
            pending.append((key, raw_id, base))
    if done:
        raise ValueError("已处理的校对范围变化")
    if not pending:
        return None
    key, raw_id, base = pending[0]
    line = await db.get(seg, key)
    version = await db.get(raw, raw_id)
    if not line or not version or version.payload.get("simulated") is not False:
        raise ValueError("缺少真实原文")
    anchor = await corr.raw_anchor(db, line, version, require_receipt=True)
    if not anchor and base and version.parent_version_id:
        anchor = await corr.raw_anchor(db, line, version, require_receipt=False)
    if not anchor:
        raise ValueError("缺少真实识别证据")
    spec = corr.RealCorrection(
        session_id=live.id,
        content_id=live.content_id,
        segment_id=key,
        raw_version_id=raw_id,
        base_version_id=base,
        anchor_id=anchor.id,
        neighbor_versions={k: v[0] for k, v in (await corr._neighbors(db, line)).items()},
        glossary_versions=await corr._glossary_ids(db, live.creator_id),
        seed_hash=canonical_sha256([term.model_dump(mode="json") for term in seed]),
    )
    await _snapshot(db, live.content_id, spec, lock=False, allow_calibrated=True)
    return TaskDraft(
        kind=corr.KIND,
        handler=corr.HANDLER,
        queue="realtime_analysis",
        workflow_key="live_segment",
        workflow_version="0.5",
        scope_key=str(key),
        node_id="correct",
        content_id=live.content_id,
        semantic_inputs=spec.model_dump(mode="json"),
        external_side_effects=True,
        config_signature=canonical_sha256(
            {"prompt": corr.PROMPT, "pilot": bound.model_dump(mode="json"), "seed": spec.seed_hash}
        ),
    )


async def _next_layout(
    db: AsyncSession, live: LiveSession, pilot: ReadingLayoutPilot, done: dict[str, str]
) -> TaskDraft | None:
    bound = await bind_text_pilot(db, pilot, None, live.content_id)
    if not bound or bound.session_id != live.id:
        raise ValueError("分段场次未授权")
    await layout._authorize(db, live.content_id, bound)
    seg = TranscriptSegment
    rows = await db.execute(
        select(seg.part_no, seg.sequence_no)
        .where(seg.content_id == live.content_id)
        .order_by(seg.part_no, seg.sequence_no)
    )
    keys = {(p, n // WINDOW_SIZE) for p, n in rows}
    docs = {document_id(live.content_id, p, w): (p, w) for p, w in sorted(keys)}
    heads = dict(
        (
            await db.execute(
                select(Document.id, Document.current_version_id).where(Document.id.in_(docs))
            )
        ).all()
    )
    if any(str(heads.get(UUID(k))) != v or UUID(k) not in docs for k, v in done.items()):
        raise ValueError("已重算的分段结果有新修改")
    for key, (part, index) in docs.items():
        if str(key) in done:
            continue
        lines = await layout.read_window(db, live.content_id, part, index)
        if not any(row.text.strip() for row in target_lines(lines, index)):
            continue
        return layout._layout_draft(
            live.content_id,
            part,
            index,
            lines,
            await layout.prompt_versions(db),
            None,
            bound,
            window_boundaries(lines, await audio_boundaries(db, live.content_id)),
        )
    return None


async def plan_upstream(
    db: AsyncSession,
    *,
    session_id: UUID,
    batch_id: str,
    code: str,
    correction: CorrectionPilot,
    reading: ReadingLayoutPilot,
    analysis: "AnalysisHandler",
    seed: tuple[Term, ...],
) -> TaskDraft | None:
    """仅在已完成前一单后规划本阶段下一单。None 表示本阶段没有待建项。"""
    from finintel import quality_correction_retry as once
    from finintel.quality_batch import BATCH_ID, SESSION_IDS, bind_quality_batch

    if (
        batch_id != BATCH_ID
        or session_id not in SESSION_IDS
        or code not in {"PT-003", corr.PROMPT, layout.PROMPT}
    ):
        raise ValueError("不在限定重算范围")
    live = await db.get(LiveSession, session_id)
    if not live or live.state != "CLOSED" or not live.ended_at:
        raise ValueError("需要已结束的场次")
    if code == "PT-003":
        from finintel.timeline.quality_windows import plan_window

        plan = await plan_window(db, analysis, session_id)
        return plan.draft if plan else None
    kind = corr.KIND if code == corr.PROMPT else layout.KIND
    rows = await db.execute(
        select(
            Task.state,
            Task.input_manifest["scope_key"].astext,
            Task.result_manifest["result_version_ids"][0].astext,
            Task.input_manifest["quality_batch"]["prompt_ids"],
            Task.id,
            Task.input_manifest[once.KEY],
        ).where(
            Task.content_id == live.content_id,
            Task.kind == kind,
            Task.input_manifest["quality_batch"]["batch_id"].astext == batch_id,
        )
    )
    prompts = await analysis.stack.prompts.published_snapshot(code)
    ids = [str(v.id) for v in prompts.versions]
    done: dict[str, str] = {}
    failed: dict[str, UUID] = {}
    replaced: dict[str, UUID] = {}
    for state, key, result, bound_ids, task_id, proof in rows:
        if code == corr.PROMPT and session_id == once.SESSION:
            if (
                state == "FAILED"
                and proof is None
                and not result
                and ids == bound_ids
                and key not in failed
            ):
                failed[key] = task_id
                continue
            if proof is not None:
                replaced[key] = once.source_of(proof)
        if state != "SUCCESS" or not result or key in done or ids != bound_ids:
            raise ValueError("阶段有未完成、重复或已变更版本的任务")
        done[key] = result
    if (
        replaced != {k: v for k, v in failed.items() if k in done}
        or len(failed) > len(replaced) + 1
    ):
        raise ValueError("补校对与原任务不匹配")
    pending_retry = next((v for k, v in failed.items() if k not in done), None)
    if code == corr.PROMPT:
        draft = await _next_correction(db, live, correction, seed, done)
    else:
        draft = await _next_layout(db, live, reading, done)
    if not draft:
        if pending_retry:
            raise ValueError("补校对原文不存在")
        return None
    spec: corr.RealCorrection | layout.Window
    if code == corr.PROMPT:
        spec = corr.RealCorrection.model_validate(draft.semantic_inputs)
        base = spec.base_version_id
    else:
        spec = layout.Window.model_validate(draft.semantic_inputs)
        doc = await db.get(Document, UUID(draft.scope_key))
        base = doc.current_version_id if doc else None
    batch: dict[str, object] = {
        "batch_id": batch_id,
        "session_id": str(session_id),
        "base_version_id": str(base) if base else None,
        "prompt_ids": ids,
    }
    await verify_text(db, batch, spec)
    bound_draft = bind_quality_batch(draft, batch)
    if pending_retry:
        source, permit = await once.checked_source(db, pending_retry)
        return once.replacement(source, permit, bound_draft)
    return bound_draft
