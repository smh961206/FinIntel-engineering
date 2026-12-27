"""PT-010 专题版。报告结构沿用 report v1，章节语义契约独立版本化。"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from finintel.ai.models import PromptEnvelope
from finintel.ai.prompt_governance import template_owns_business_rules
from finintel.ai.resources import canonical_sha256
from finintel.ai.summary_stages import edition_sources, full_chapter_page
from finintel.db.models import Task
from finintel.runtime.service import TaskDraft

from .hierarchy import SummaryNode
from .summary_plan import Pending
from .transcript_final import FrozenInput, final_transcript_payload

type Output = dict[str, Any]
MARKER = "专题版 v1."
SUPPLEMENT = "补充"
OVERVIEW = "综述"
DETAIL = "详述"


@dataclass(frozen=True)
class Edition:
    pending: Pending
    overview: Output | None
    runs: tuple[str, ...]
    local_fallback: bool = False


def phase_requirements(
    phase: str,
    compact: bool,
    template: str,
    variables: Mapping[str, Any] | None = None,
) -> str | None:
    if variables is not None and template_owns_business_rules(variables):
        return None
    # 新版详述由已冻结的 PT-010 管理篇幅，避免重试时通用字数上限覆盖编辑要求。
    if phase == DETAIL and ("详述策略：" in template or "【详述】" in template):
        mode = "精简详述" if compact else "常规详述"
        return f"只写{mode}，按详述策略展开。仅引用直接支持各观点的短编号。"
    detail_instruction = (
        "只写详述，按原文实际主题和小标题组织；主题数和小节数由内容决定，"
        + "不预设或压成固定数量。"
    )
    instruction = {
        OVERVIEW: "只写核心结论与专题，按重要性概括，禁止罗列章节。",
        SUPPLEMENT: "只写补充要点与真实互动回应，每节一个问题，不重复outline。",
        DETAIL: detail_instruction,
    }[phase]
    detail = (
        "只保留最关键的小节，数量按实际重点决定，每节40字以内。"
        if compact
        else (
            "按实际内容展开，不预设或压成固定章节数；材料充分时每节用三到五句、"
            "约一百二十至一百八十字说明具体情境、过程、理由或适用条件，"
            "不能只写一句概括。证据不足时少写或合并，不得凑字数。"
        )
    )
    return instruction + detail + "仅引用直接支持各观点的短编号。"


def plan_edition(
    frozen: FrozenInput,
    draft: TaskDraft,
    node: SummaryNode,
    chapters: tuple[Output, ...],
    tasks: dict[str, Task],
    truncated: set[str],
    invalid: set[str] | None = None,
) -> Edition:
    # 短场全量带入。长场使用逐层归并并经证据校验的上层材料。
    lines = node.lines
    if (
        len(frozen.coverage.lines) <= 64
        and sum(len(x.text) + len(x.raw_text) for x in frozen.coverage.lines) <= 18000
    ):
        lines = frozen.coverage.lines
    overview = None
    runs: tuple[str, ...] = ()
    phases = (
        (OVERVIEW, SUPPLEMENT, DETAIL)
        if any(v in frozen.summary.task.body for v in ("专题版 v1.2", "专题版 v1.3"))
        and len(frozen.coverage.lines) > 3
        else (OVERVIEW, DETAIL)
    )
    invalid = invalid or set()
    for phase in phases:
        brief: list[Output] = (
            [{"heading": b["heading"], "text": b["text"]} for b in overview["sections"]]
            if overview
            else []
        )
        for compact in (False, True):
            job = replace(
                draft,
                semantic_inputs={
                    **draft.semantic_inputs,
                    "edition": phase,
                    "compact": compact,
                    "source": canonical_sha256({"payload": node.payload, "overview": overview}),
                },
            )
            key = job.idempotency_key()
            fallback = key in invalid or (compact and key in truncated)
            if not compact and key in truncated:
                continue
            prior = tasks.get(key)
            if not fallback and prior and prior.state == "SUCCESS" and phase != DETAIL:
                part = prior.result_manifest["output"]
                overview = combined(overview, part) if overview else part
                runs = (*runs, prior.result_manifest["run_id"])
                break
            payload = {
                **node.payload,
                "content_meta": {**node.payload["content_meta"], "scope": "整场"},
                "edition": phase,
                "chapters": [ch["brief"][:280] for ch in chapters[:8]],
                "outline": brief,
                "final_transcript": final_transcript_payload(lines),
            }
            requirements = phase_requirements(
                phase, compact, frozen.summary.task.body, frozen.summary.task.variables
            )
            if requirements is None:
                payload.pop("requirements", None)
            else:
                payload["requirements"] = requirements
            return Edition(
                Pending(job, SummaryNode(lines, payload, True)),
                overview,
                runs,
                local_fallback=fallback,
            )
    raise ValueError("缺少综合节点")


def assembly_fallback(job: TaskDraft) -> TaskDraft:
    """把已结算但不可复用的综合节点改为无外部调用的本地汇编。"""

    key = job.idempotency_key()
    return replace(
        job,
        external_side_effects=False,
        semantic_inputs={**job.semantic_inputs, "assemble_from": key},
    )


def compact_envelope(envelope: PromptEnvelope, *, replay: bool = False) -> PromptEnvelope:
    """只在单次请求使用短引用，登记原始定位供审计。"""
    refs = {a.ref: f"s{i}" for i, a in enumerate(envelope.anchors, 1)}
    payload = envelope.payload
    if full_chapter_page(payload) and not replay:
        # 每条冻结原文单列引用目标，避免按整页导航只选一个引用。
        # 不改变原始分页、检查点以及归并和综合阶段的主题结构。
        timeline = [
            {"heading": f"原文 {i}", "anchor_refs": [ref]} for i, ref in enumerate(refs.values(), 1)
        ]
    else:
        timeline = [
            {"heading": e["heading"], "anchor_refs": [refs[r] for r in e["anchor_refs"]]}
            for e in payload["timeline"]
        ]
    compact_payload = {**payload, "timeline": timeline}
    if "corrections" in payload:
        compact_payload["corrections"] = {refs[k]: v for k, v in payload["corrections"].items()}
    if "final_transcript" in payload:
        compact_payload["final_transcript"] = [
            {"ref": refs[item["ref"]], "text": item["text"]} for item in payload["final_transcript"]
        ]
    return envelope.model_copy(
        update={
            "anchors": tuple(
                a.model_copy(
                    update={"ref": refs[a.ref], "location": {**a.location, "original_ref": a.ref}}
                )
                for a in envelope.anchors
            ),
            "payload": compact_payload,
        }
    )


def restore(output: Output, envelope: PromptEnvelope) -> Output:
    refs = {a.ref: a.location["original_ref"] for a in envelope.anchors}
    return {
        **output,
        "brief_anchor_refs": [refs[r] for r in output["brief_anchor_refs"]],
        "sections": [
            {**b, "anchor_refs": [refs[r] for r in b["anchor_refs"]]} for b in output["sections"]
        ],
    }


def validate_edition(output: Output, node: SummaryNode) -> None:
    phase = node.payload["edition"]
    if phase == "概览":
        phase = OVERVIEW
    seen = set()
    kinds = set()
    banned = edition_sources(node.payload)
    banned.update(x.text.strip() for x in node.lines)
    banned.update(x.raw_text.strip() for x in node.lines)
    headings = {e["heading"].strip() for e in node.payload["timeline"]}
    if output["title"].strip() in {
        "",
        "整场总结",
        "总结标题",
        "直播总结",
        "整场总结 · 分章汇编",
    } or output["brief"].startswith("本场依次谈到"):
        raise ValueError("缺少主题归纳")
    for section in output["sections"]:
        parts = [s.strip() for s in section["heading"].replace("|", "｜").split("｜")]
        text = section["text"].strip()
        if (
            not all(parts)
            or not text
            or text in seen
            or parts[-1] in headings
            or text in banned
            or "逐字稿摘录" in text
            or (
                phase == OVERVIEW
                and (len(parts) != 2 or parts[0] not in {"结论", "专题", "要点", "回应"})
            )
            or (phase == SUPPLEMENT and (len(parts) != 2 or parts[0] not in {"要点", "回应"}))
            or (phase == DETAIL and (len(parts) != 3 or parts[0] != DETAIL))
        ):
            raise ValueError("专题格式错误或直接复述时间轴")
        kinds.add(parts[0])
        seen.add(text)
    if phase == OVERVIEW and not {"结论", "专题"} <= kinds:
        raise ValueError("缺少核心结论或专题")


def combined(overview: Output, detail: Output) -> Output:
    sections = overview["sections"] + detail["sections"]
    if len({s["text"].strip() for s in sections}) != len(sections):
        raise ValueError("章节重复")
    return {
        **overview,
        "sections": sections,
        "limitations": list(dict.fromkeys(overview["limitations"] + detail["limitations"])),
    }
