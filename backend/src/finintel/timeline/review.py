"""已结束场次的只读评测输入。只接受与业务运行及当前授权一致的样本。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from finintel.ai.models import AgentLimits, AgentRequest, PromptEnvelope, RunMode
from finintel.ai.prompt_governance import without_legacy_requirements
from finintel.ai.prompt_review import ReviewSpec, source_task
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.config.models import AnalysisPilot
from finintel.db.models import DocumentVersion, LiveSession, Task
from finintel.live_policy import authorized_session

from .analysis import eligible
from .delta import Batch
from .edition import compact_envelope, phase_requirements
from .generation import window_request
from .revision import read_inputs
from .transcript_final import (
    NO_TOOLS,
    ReplayReport,
    analysis_envelope,
    page_payload,
    ready_coverage,
    summary_payload,
    windows,
)


def verify_input(
    envelope: PromptEnvelope, expected: str, versions: tuple[UUID, ...], source: tuple[UUID, ...]
) -> None:
    if (
        not source
        or versions != source
        or canonical_sha256(envelope.model_dump(mode="json")) != expected
    ):
        raise ValueError("无法精确重建历史输入，请选择其他运行")


async def analysis_request(
    runtime: AgentRuntime, spec: ReviewSpec, pilot: AnalysisPilot
) -> AgentRequest:
    body = spec.request
    code = body.task_code
    content = spec.content_id
    if not content or not body.source_run_id or code not in ("PT-003", "PT-004", "PT-010"):
        raise ValueError("缺少直播评测来源")
    live = code == "PT-003"
    async with runtime.database.session() as db:
        run, task = await source_task(db, body.source_run_id, code)
        meta = task.input_manifest["semantic_inputs"]
        sid = UUID(meta["session_id"])
        session = await db.get(LiveSession, sid)
        if (
            session is None
            or session.state != "CLOSED"
            or not session.ended_at
            or task.content_id != content
            or session.content_id != content
            or meta["code"] != code
            or task.input_manifest.get("runtime_handler") != "live.analysis"
            or run.model_snapshot.get("provider") != "deepseek"
            or await eligible(db, sid) != content
        ):
            raise ValueError("仅支持已结束且仍有效的真实直播分析")
        if pilot.session_id == "account":
            if await authorized_session(db, content, "timeline" if live else "summary") != sid:
                raise ValueError("本场分析授权已失效")
        elif pilot.session_id != sid:
            raise ValueError("超出单场分析授权")
        manifest = run.input_manifest
        source = tuple(UUID(key) for key in manifest["input_version_ids"])
        coverage = await ready_coverage(db, sid)
        lines = tuple(line for line in coverage.lines if line.raw_version_id in source)
        if not lines:
            raise ValueError("未找到历史逐字稿")
        if live:
            ids = tuple(line.anchor_id for line in lines)
            inputs = await read_inputs(db, content, set(ids))
            batch = Batch(
                session_id=sid,
                fence=manifest["fence"],
                anchor_ids=ids,
                corrected=inputs.corrected,
                entity_hash=inputs.entity_hash,
                delta={"base_version_ref": meta["base"]},
            )
        elif code == "PT-010" and "analysis_payload" not in manifest:
            if not meta.get("base") or not meta.get("edition"):
                raise ValueError("旧运行缺少精确的整场输入，请选择有基线的专题版")
            prior = await db.get(DocumentVersion, UUID(meta["base"]))
            if not prior or prior.schema_version != "transcript_final_v1":
                raise ValueError("整场基线不可用")
            report = ReplayReport.model_validate(
                {k: prior.payload[k] for k in ReplayReport.model_fields}
            )
            if report.coverage != coverage:
                raise ValueError("历史稿件已变化")
            outline: list[dict[str, str]] = []
            parts = Task.input_manifest["semantic_inputs"]
            for phase in ("综述", "补充", "详述"):
                if phase == meta["edition"]:
                    break
                result = (
                    await db.scalars(
                        select(Task.result_manifest).where(
                            Task.content_id == content,
                            Task.kind == task.kind,
                            Task.state == "SUCCESS",
                            parts["digest"].astext == meta["digest"],
                            parts["code"].astext == code,
                            parts["edition"].astext == phase,
                            parts["base"].astext == meta["base"],
                        )
                    )
                ).one_or_none()
                if result:
                    outline.extend(
                        {"heading": item["heading"], "text": item["text"]}
                        for item in result["output"]["sections"]
                    )
    base = None
    keys = manifest["prompt_version_ids"]
    snap = await runtime.prompts.historical_snapshot(
        code, (UUID(keys[0]), UUID(keys[1]), UUID(keys[2]))
    )
    if live:
        req = await window_request(runtime, content, batch, simulated=False, historical=True)
        envelope = req.envelope.model_copy(
            update={
                "payload": without_legacy_requirements(req.envelope.payload, snap.task.variables)
            }
        )
        if "analysis_watermark" in manifest:
            envelope = envelope.model_copy(
                update={
                    "payload": {**envelope.payload, "watermark": manifest["analysis_watermark"]}
                }
            )
        versions = req.input_version_ids
        base = req.base_version_ref
    else:
        if code == "PT-004":
            if lines not in windows(coverage):
                raise ValueError("分窗已变化")
            payload = page_payload(lines)
        elif "analysis_payload" in manifest:
            payload = {
                **manifest["analysis_payload"],
                "corrections": {str(x.anchor_id): x.text for x in lines if x.text != x.raw_text},
            }
        else:
            payload = summary_payload(
                coverage,
                (
                    {
                        "entries": list(report.timeline),
                        "coverage_notes": list(report.coverage_notes),
                    },
                ),
            )
            payload["content_meta"] = {**payload["content_meta"], "scope": "整场"}
            requirements = phase_requirements(
                meta["edition"],
                meta["compact"],
                snap.task.body,
                snap.task.variables,
            )
            payload.update(
                edition=meta["edition"],
                outline=outline,
                chapters=[ch["brief"][:280] for ch in report.chapters[:8]],
                corrections={str(x.anchor_id): x.text for x in lines if x.text != x.raw_text},
            )
            if requirements is not None:
                payload["requirements"] = requirements
        envelope = analysis_envelope(snap, coverage, lines, payload)
        if code == "PT-010":
            envelope = compact_envelope(envelope)
        versions = tuple(
            sorted(
                {
                    key
                    for line in lines
                    for key in (line.raw_version_id, line.corrected_version_id)
                    if key
                }
            )
        )
    envelope = envelope.model_copy(update={"as_of": datetime.fromisoformat(manifest["as_of"])})
    verify_input(envelope, manifest["envelope_hash"], versions, source)
    return AgentRequest(
        task_code=code,
        model_role="live_analysis" + (".pro" if body.review_model == "pro" else ""),
        mode=RunMode.PIPELINE,
        envelope=envelope,
        input_version_ids=versions,
        base_version_ref=base,
        approvals=NO_TOOLS,
        limits=AgentLimits(
            max_rounds=1,
            max_tool_calls=0,
            max_input_tokens=46000,
            max_output_tokens=2500,
            deadline_seconds=90,
        ),
        analysis_content_cap=(content, pilot.limit_cny, pilot.max_calls),
    )
