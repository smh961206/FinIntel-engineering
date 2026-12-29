"""历史直播单阶段重做兼容逻辑，供离线回归使用。ADR-330 已撤销用户接口。"""

from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaSegment,
    PromptTemplate,
    PromptVersion,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageReservation,
)
from finintel.history import visible
from finintel.live_policy import STAGES, Stage, authorized_session
from finintel.runtime.errors import RerunNotAllowed
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TASK_TERMINAL_STATES, JoinPolicy
from finintel.timeline.final_store import current
from finintel.timeline.transcript_final import ReplayReport, ready_coverage
from finintel.transcription.persistence import Input, _media
from finintel.transcription.reading_layout import (
    WINDOW_SIZE,
    candidates,
    document_id,
    input_digest,
    needs_semantic_selection,
    target_lines,
    window_boundaries,
)
from finintel.transcription.reading_layout_jobs import Window, prompt_versions, read_window
from finintel.transcription.reading_query import audio_boundaries
from finintel.transcription.real_correction import RealCorrection, _neighbors, raw_anchor


class LiveReprocessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Stage
    sequence: int | None = Field(default=None, ge=0)
    confirm: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class LiveReprocessResult(BaseModel):
    digest: str
    scope: str
    impact: str
    cost: str
    task_id: UUID | None = None


@dataclass(frozen=True)
class Prepared:
    source: Task
    draft: TaskDraft
    preview: LiveReprocessResult


async def _head(db: AsyncSession, key: UUID, content_id: UUID, kind: str) -> DocumentVersion:
    doc = await db.get(Document, key)
    if (
        doc
        and doc.content_id == content_id
        and doc.kind == kind
        and doc.state == "active"
        and doc.current_version_id
    ):
        v = await db.get(DocumentVersion, doc.current_version_id)
        if v and v.origin != "human":
            return v
    raise RerunNotAllowed("缺少可用版本或已有人工修订。")


async def prepare(db: AsyncSession, sid: UUID, req: LiveReprocessRequest) -> Prepared:
    live = await db.scalar(
        select(LiveSession).where(LiveSession.id == sid, visible("live", LiveSession.id))
    )
    if not live or await authorized_session(db, live.content_id, req.stage) != sid:
        raise RerunNotAllowed("场次不可见或阶段未授权。")
    cid = live.content_id
    stage = req.stage
    external_side_effects = stage != "timeline"
    kind = next(k for k, v in STAGES.items() if v == stage)
    whole = stage in ("timeline", "summary")
    if whole != (req.sequence is None):
        raise RerunNotAllowed("分片操作需指定序号，整场操作请勿填写序号。")
    active = await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == cid,
            Task.kind.in_(STAGES.keys()),
            Task.state.not_in(TASK_TERMINAL_STATES),
        )
        .limit(1)
    )
    if active and stage != "summary":
        raise RerunNotAllowed("本场仍有处理中的任务，请等待完成后再预览。")
    if await db.scalar(
        select(UsageReservation.id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .where(
            Task.content_id == cid, UsageReservation.state.in_(("reserved", "submitted", "unknown"))
        )
        .limit(1)
    ):
        raise RerunNotAllowed("本场存在未结算调用，请先对账。")
    search = select(Task).where(Task.content_id == cid, Task.kind == kind, visible("task", Task.id))
    field = Task.input_manifest["semantic_inputs"]
    scope = "整场"
    hold = None
    base = None
    extra: dict[str, object] = {}
    cost = "按实际用量以人民币结算。执行时确定服务单价和返回用量，无法预估总额。"
    if whole:
        if live.state != "CLOSED":
            raise RerunNotAllowed("请等待自然下播和自动总结完成。")
        _, head = await current(db, sid, cid)
        if not head or (stage == "timeline" and not head.agent_run_id):
            raise RerunNotAllowed("需要已发布的真实整场总结。")
        report = ReplayReport.model_validate(
            {k: head.payload[k] for k in ReplayReport.model_fields}
        )
        if report.coverage != await ready_coverage(db, sid, wait_layout=True):
            raise RerunNotAllowed("逐字稿或缺口已经变化，请等待自动更新。")
        base = head.id
        extra["report"] = str(base)
        if stage == "timeline":
            key = await db.scalar(
                select(Document.id).where(
                    Document.content_id == cid,
                    Document.kind == "timeline",
                    Document.state == "active",
                )
            )
            if not key:
                raise RerunNotAllowed("没有可重建的主题基线。")
            extra["timeline"] = str((await _head(db, key, cid, "timeline")).id)
            impact = "复用总结内的最终主题和原文引用，重建机器时间轴，保留旧版本。"
            cost = "本地重建，不调用模型。"
        else:
            search = search.where(Task.id == UUID(head.payload["task_id"]))
            impact = "复用已核对的逐字稿、主题和章节，重新生成整场总结，保留旧版与时间轴。"
    else:
        assert req.sequence is not None
        line = await db.scalar(
            select(TranscriptSegment).where(
                TranscriptSegment.content_id == cid,
                TranscriptSegment.sequence_no == req.sequence,
                TranscriptSegment.part_no == 1,
            )
        )
        if not line:
            raise RerunNotAllowed("找不到已登记的分片，请核对从 0 开始的序号。")
        raw = await _head(db, line.raw_document_id, cid, "raw_asr")
        if raw.payload.get("simulated") is not False:
            raise RerunNotAllowed("仅允许真实已登记的转写。")
        anchor = await raw_anchor(
            db, line, raw, require_receipt=stage == "correction" and raw.parent_version_id is None
        )
        if not anchor:
            raise RerunNotAllowed("原始引用不完整。")
        scope = f"分片 {req.sequence} · {line.start_ms / 1000:.3f}–{line.end_ms / 1000:.3f} 秒"
        base = raw.id
        if stage == "asr":
            search = search.where(
                field["artifact_id"].astext == str(line.artifact_id), Task.state == "SUCCESS"
            )
            impact = (
                "复用原音频，生成独立候选原稿，可在新任务中查看。当前稿、人工修改和下游保持不变。"
            )
        elif stage == "correction":
            if not raw.body.strip() or not line.corrected_document_id:
                raise RerunNotAllowed("需要非空原稿和已发布的机器校对版本。")
            base = (await _head(db, line.corrected_document_id, cid, "transcript")).id
            search = search.where(
                field["segment_id"].astext == str(line.id), Task.state == "SUCCESS"
            )
            impact = "复用当前原稿和原词库配置，发布新校对版本。后续排版由原流程检查。"
        else:
            w = req.sequence // WINDOW_SIZE
            key = document_id(cid, 1, w)
            search = search.where(Task.input_manifest["scope_key"].astext == str(key))
            doc = await db.get(Document, key)
            base = (await _head(db, key, cid, "transcript")).id if doc else None
            lines = await read_window(db, cid, 1, w)
            targets = target_lines(lines, w)
            if not any(x.text.strip() for x in targets):
                raise RerunNotAllowed("所选分片没有有效文本。")
            scope = f"分片 {targets[0].sequence_no}～{targets[-1].sequence_no}"
            impact = "参考相邻内容，只更新所选分片范围内的语义断点。"
            breaks = window_boundaries(lines, await audio_boundaries(db, cid))
            external_side_effects = needs_semantic_selection(candidates(lines, w, breaks))
            if not external_side_effects:
                cost = "所选分片没有可选句末，在本地处理，不调用模型。"
    source = await db.scalar(search.order_by(Task.created_at.desc(), Task.id.desc()).limit(1))
    if not source or await TaskRuntime.reconciliation_required(db, source):
        raise RerunNotAllowed("缺少可复用的原任务，或需先对账。")
    m = source.input_manifest
    spec = dict(m["semantic_inputs"])
    handler = m["runtime_handler"]
    if stage == "summary":
        assert head is not None
        if spec.get("summary_stage") in ("overview", "detail", "regenerate"):
            from finintel.timeline.manual import (
                only_recovered_holds,
                published_chapters,
                regeneration_resume,
            )

            chapter_task = await published_chapters(db, head, source, report)
            if active and not await only_recovered_holds(db, chapter_task, report):
                raise RerunNotAllowed("本场仍有处理中的任务，请等待完成后再预览。")
            extra.update(summary_stage="regenerate", chapter_task_id=str(chapter_task.id))
            retry, steps = await regeneration_resume(db, head, source, chapter_task, report)
            extra.update(retry)
            impact = "复用本场已核验的分章和引用，重新生成概览与详述。保留旧报告和时间轴。"
            if steps:
                detail = f"和 {len(steps) - 1} 页详述" if len(steps) > 1 else ""
                impact = f"复用分章及上次已核验的概览{detail}，保留旧报告和时间轴。"
                if conflicts := retry.get("conflicting_detail_pages"):
                    assert isinstance(conflicts, list)
                    cost = (
                        f"有 {len(conflicts)} 页详述重复。确认后仅对重复页和缺失页调用模型并计费。"
                        + cost
                    )
                else:
                    cost = "仅缺失的详述页会调用模型。" + cost
            else:
                cost = "概览与详述会分别调用模型，长场可能拆分多次调用。" + cost
                if retry:
                    impact = "上次重算未完成，当前配置下无可复用的概览和详述。" + impact
        elif active:
            raise RerunNotAllowed("本场仍有处理中的任务，请等待完成后再预览。")
        elif not head.agent_run_id:
            raise RerunNotAllowed("缺少可核验的整场总结来源。")
    if stage == "asr":
        assert line
        assert anchor
        original = Input.model_validate(spec)
        media = await db.get(MediaSegment, anchor.media_segment_id)
        if (
            not media
            or original.content_id != cid
            or original.sequence_no != line.sequence_no
            or original.audio.sha256 != raw.input_hash
        ):
            raise RerunNotAllowed("音频与原始任务不匹配。")
        audio = replace(original.audio, start_ms=line.start_ms)
        if await _media(db, original.artifact_id, audio) != (cid, media.id):
            raise RerunNotAllowed("原音频不可用。")
        hold = original.artifact_id
        spec = original.model_copy(update={"audio": audio}).model_dump(mode="json")
    elif stage == "correction":
        assert line
        assert anchor
        original_c = RealCorrection.model_validate(spec)
        if (
            original_c.content_id != cid
            or original_c.session_id != sid
            or handler != "live_correct_real"
        ):
            raise RerunNotAllowed("原校对任务与场次不符。")
        spec.update(
            raw_version_id=str(raw.id),
            anchor_id=str(anchor.id),
            base_version_id=str(base),
            neighbor_versions={k: str(v[0]) for k, v in (await _neighbors(db, line)).items()},
        )
        prompt_ids = list(
            map(
                str,
                await db.scalars(
                    select(PromptVersion.id)
                    .join(
                        AgentPromptVersion, AgentPromptVersion.prompt_version_id == PromptVersion.id
                    )
                    .join(AgentRun, AgentRun.id == AgentPromptVersion.agent_run_id)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .where(
                        TaskAttempt.task_id == source.id,
                        AgentRun.agent_kind == "PT-025",
                        AgentRun.state == "VALIDATED",
                        PromptVersion.state == "published",
                    )
                    .distinct()
                    .order_by(PromptVersion.id)
                ),
            )
        )
        if len(prompt_ids) != 3 and source.result_manifest.get("local_noop") is True:
            rows = (
                await db.execute(
                    select(PromptTemplate.code, PromptVersion.id)
                    .join(PromptVersion, PromptVersion.template_id == PromptTemplate.id)
                    .where(
                        PromptTemplate.code.in_(("G-001", "F-001", "PT-025")),
                        PromptVersion.state == "published",
                    )
                )
            ).all()
            current_prompts = {code: str(identifier) for code, identifier in rows}
            if set(current_prompts) == {"G-001", "F-001", "PT-025"}:
                prompt_ids = [current_prompts[code] for code in ("G-001", "F-001", "PT-025")]
        extra["prompt_ids"] = prompt_ids
        if len(prompt_ids) != 3:
            raise RerunNotAllowed("原校对模板已变化或未发布。")
    elif stage == "reading":
        # 手动重算使用当前窗口与基线，不继承上次系统补偿绑定的失败任务。
        spec.pop("boundary_after", None)
        window = Window.model_validate(spec)
        if (
            window.content_id != cid
            or window.window != w
            or not window.pilot_hash
            or window.prompt_version_ids != await prompt_versions(db)
        ):
            raise RerunNotAllowed("分段授权或模板已变化。")
        spec["digest"] = input_digest(lines)
        spec.pop("audio_gap_after", None)
        if breaks:
            spec["audio_gap_after"] = list(breaks)
    else:
        handler = "live.analysis"
        spec = {
            "session_id": str(sid),
            "code": "PT-010" if stage == "summary" else "PT-004",
            "digest": report.input_hash,
            **extra,
        }
    marker = {
        "stage": stage,
        "sequence": req.sequence,
        "session": str(sid),
        "source": str(source.id),
        "base": str(base) if base else None,
        **extra,
    }
    digest = canonical_sha256([marker, spec, m["config_signature"]])
    preview = LiveReprocessResult(digest=digest, scope=scope, impact=impact, cost=cost)
    draft = TaskDraft(
        kind=kind,
        queue=m["runtime_queue"],
        workflow_key=source.workflow_key or kind,
        workflow_version=source.workflow_version or "1",
        scope_key=str(sid) if whole else m["scope_key"],
        node_id=m["node_id"],
        semantic_inputs=spec,
        config_signature=m["config_signature"],
        content_id=cid,
        handler=handler,
        external_side_effects=external_side_effects,
        hold_artifact_id=hold,
        input_manifest={
            "manual_live": marker,
            "preview_digest": digest,
            "preview": preview.model_dump(mode="json"),
        },
        rerun_generation=source.id.int,
    )
    return Prepared(source, draft, preview)


async def reprocess(
    runtime: TaskRuntime, sid: UUID, req: LiveReprocessRequest
) -> LiveReprocessResult:
    try:
        async with runtime.database.session() as db:
            if req.confirm:
                prior = await db.scalar(
                    select(Task)
                    .join(LiveSession, LiveSession.content_id == Task.content_id)
                    .where(
                        LiveSession.id == sid,
                        visible("live", LiveSession.id),
                        visible("task", Task.id),
                        Task.input_manifest["preview_digest"].astext == req.confirm,
                        Task.rerun_of_task_id.is_not(None),
                    )
                )
                if prior:
                    marker = prior.input_manifest["manual_live"]
                    if marker["stage"] != req.stage or marker["sequence"] != req.sequence:
                        raise RerunNotAllowed("确认范围不匹配。")
                    return LiveReprocessResult.model_validate(
                        prior.input_manifest["preview"]
                    ).model_copy(update={"task_id": prior.id})
            prepared = await prepare(db, sid, req)
        if req.confirm is None:
            return prepared.preview
        if req.confirm != prepared.preview.digest:
            raise RerunNotAllowed("预览已过期，请重新核对。")

        async def guard(db: AsyncSession) -> None:
            await db.scalar(select(LiveSession.id).where(LiveSession.id == sid).with_for_update())
            if (await prepare(db, sid, req)).preview.digest != req.confirm:
                raise RerunNotAllowed("任务输入已经改变，请重新预览。")

        view = await runtime._create_task_transaction(
            prepared.draft,
            dependency_ids=(),
            join_policy=JoinPolicy.SUCCESS,
            rerun_of_task_id=prepared.source.id,
            guard=guard,
        )
        return prepared.preview.model_copy(update={"task_id": view.task.id})
    except IntegrityError as exc:
        raise RerunNotAllowed("该操作已受理，请在任务中心查看。") from exc
    except (ValueError, KeyError) as exc:
        raise RerunNotAllowed("当前媒体、授权、模板或版本无法复用。") from exc
