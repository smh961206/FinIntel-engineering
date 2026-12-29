"""已结束场次的只读评测输入。只接受与业务运行及当前授权一致的样本。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from finintel.ai.models import AgentLimits, AgentRequest, PromptEnvelope, RunMode
from finintel.ai.prompt_governance import without_legacy_requirements
from finintel.ai.prompt_review import ReviewSpec, source_task
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.ai.summary_stages import compact_summary_refs, summary_profile
from finintel.config.models import AnalysisPilot
from finintel.db.models import DocumentVersion, LiveSession, Task
from finintel.live_policy import authorized_session

from .analysis import eligible
from .delta import Batch
from .edition import compact_envelope, phase_requirements
from .generation import window_request
from .live_summary import single_live_window_payload
from .revision import read_inputs
from .transcript_final import (
    NO_TOOLS,
    ReplayReport,
    analysis_envelope,
    final_transcript_payload,
    page_payload,
    ready_coverage,
    summary_payload,
    windows,
)
from .window_review import check_window_sources, settled_window


def verify_input(
    envelope: PromptEnvelope, expected: str, versions: tuple[UUID, ...], source: tuple[UUID, ...]
) -> None:
    if (
        not source
        or versions != source
        or canonical_sha256(envelope.model_dump(mode="json")) != expected
    ):
        raise ValueError("无法精确重建历史输入，请选择其他运行")


def verify_summary_input(
    envelope: PromptEnvelope,
    manifest: dict[str, Any],
    versions: tuple[UUID, ...],
    source: tuple[UUID, ...],
    profile: object,
) -> PromptEnvelope:
    # 采用最终稿与记录请求类型之间有一版只保留 final_transcript。
    # 两种历史格式都必须通过同一批原始版本和完整输入哈希核验。
    expected = manifest["envelope_hash"]
    if (
        profile is None
        and "analysis_payload" in manifest
        and "final_transcript" in envelope.payload
        and "corrections" in envelope.payload
        and canonical_sha256(envelope.model_dump(mode="json")) != expected
    ):
        payload = dict(envelope.payload)
        del payload["corrections"]
        envelope = envelope.model_copy(update={"payload": payload})
    verify_input(envelope, expected, versions, source)
    return envelope


def legacy_page_payload(current: dict[str, Any]) -> dict[str, Any]:
    """重建 v1.1 以前最终时间轴的宿主 requirements，仅供历史评测摘要核验。"""
    groups = current["continuous_groups"]
    grouping = (
        f"共{len(groups)}个独立区间。必须输出恰好{len(groups)}条 entries，"
        "第 i 条的 anchor_refs 直接复制 continuous_groups 中第 i 个数组。"
        if len(groups) > 1
        else "只有一个连续区间，可根据主题变化拆分。"
    )
    requirements = (
        '最外层必须是 {"decision":"final","output":{...}}。'
        "output 仅含 entries、coverage_notes。摘要控制在80字内。"
        f"{grouping}"
        "严禁跨组。按顺序完整引用各锚点一次，条目 state 为 closed。"
        "coverage_notes 用空数组，禁止新增其他键。"
    )
    return {**current, "requirements": requirements}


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
        original = await settled_window(db, run.id, manifest["envelope_hash"]) if live else None
        if live and "quality_refs" in meta:
            from finintel.quality_batch import CONTENT_BY_SESSION, validate_batch

            scope = task.input_manifest["quality_batch"]
            if (
                not original
                or validate_batch(scope) != sid
                or meta.get("quality_batch") != scope
                or CONTENT_BY_SESSION[sid] != content
            ):
                raise ValueError("历史短编号窗口缺少对应的完整来源")
            ids = tuple(UUID(k) for k in task.input_manifest["window_anchor_ids"])
        elif original is not None:
            ids = tuple(UUID(a.ref) for a in original.anchors)
        else:
            coverage = await ready_coverage(db, sid, wait_layout=True)
            lines = tuple(line for line in coverage.lines if line.raw_version_id in source)
            if not lines:
                raise ValueError("未找到历史逐字稿")
            ids = tuple(line.anchor_id for line in lines)
        if live:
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
                "as_of": datetime.fromisoformat(manifest["as_of"]),
                "payload": without_legacy_requirements(req.envelope.payload, snap.task.variables),
            }
        )
        if "analysis_watermark" in manifest:
            envelope = envelope.model_copy(
                update={
                    "payload": {**envelope.payload, "watermark": manifest["analysis_watermark"]}
                }
            )
        if canonical_sha256(envelope.model_dump(mode="json")) != manifest["envelope_hash"]:
            envelope = envelope.model_copy(
                update={"payload": single_live_window_payload(envelope.payload, snap.task.body)}
            )
        if original is not None:
            current_window = req.envelope
            if "quality_refs" in meta:
                from .quality_refs import short_envelope

                current_window = short_envelope(current_window, ids, meta["quality_refs"])
            check_window_sources(original, current_window)
            envelope = original
        versions = req.input_version_ids
        base = req.base_version_ref
    else:
        payloads: list[dict[str, Any]] = []
        if code == "PT-004":
            if lines not in windows(coverage):
                raise ValueError("分窗已变化")
            payload = page_payload(lines)
            payloads = [payload, legacy_page_payload(payload)]
        elif "analysis_payload" in manifest:
            stored = manifest["analysis_payload"]
            payload = {
                **{
                    key: value for key, value in stored.items() if key != "final_transcript_version"
                },
                "corrections": {str(x.anchor_id): x.text for x in lines if x.text != x.raw_text},
            }
            if (
                manifest.get("final_transcript_version") == "adopted-v1"
                or stored.get("final_transcript_version") == "adopted-v1"
            ):
                payload["final_transcript"] = final_transcript_payload(lines)
                if run.model_snapshot.get("request_profile"):
                    payload.pop("corrections", None)
        else:
            payload = summary_payload(
                coverage,
                (
                    {
                        "entries": list(report.timeline),
                        "coverage_notes": list(report.coverage_notes),
                    },
                ),
                lines,
            )
            # 旧运行未记录最终稿输入代次，严格保留旧输入摘要才能历史回放。
            if manifest.get("final_transcript_version") != "adopted-v1":
                payload.pop("final_transcript", None)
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
    if code == "PT-010":
        envelope = analysis_envelope(snap, coverage, lines, payload)
        if compact_summary_refs(payload):
            # ADR-311 前后均有 all-v1。按登记的整页或逐条导航还原短引用，再核对输入摘要。
            envelope = compact_envelope(envelope, replay=True)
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
        envelope = verify_summary_input(
            envelope, manifest, versions, source, run.model_snapshot.get("request_profile")
        )
    elif code == "PT-004":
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
        for candidate_payload in payloads:
            envelope = analysis_envelope(snap, coverage, lines, candidate_payload)
            envelope = envelope.model_copy(
                update={"as_of": datetime.fromisoformat(manifest["as_of"])}
            )
            try:
                verify_input(envelope, manifest["envelope_hash"], versions, source)
            except ValueError:
                continue
            break
        else:
            raise ValueError("无法精确重建历史输入，请选择其他运行")
    else:
        envelope = envelope.model_copy(update={"as_of": datetime.fromisoformat(manifest["as_of"])})
        verify_input(envelope, manifest["envelope_hash"], versions, source)
    return AgentRequest(
        task_code=code,
        extra_metadata={
            "request_profile": summary_profile(
                envelope.payload, run.model_snapshot.get("request_profile")
            )
        }
        if code == "PT-010"
        else {},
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
        ),
        analysis_content_cap=(content, pilot.limit_cny, pilot.max_calls),
    )
