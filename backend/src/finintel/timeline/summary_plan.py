"""PT-010 子窗口与持久检查点。只拆未调用或已结算且明确截断的节点。"""

from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft

from .coverage import Coverage
from .hierarchy import SummaryNode
from .transcript_final import summary_payload

type Output = dict[str, Any]


async def settled_lengths(db: AsyncSession, tasks: list[Task]) -> set[str]:
    failed = {
        t.id: t.idempotency_key
        for t in tasks
        if t.state == "FAILED" and t.control_reason in ("ANALYSIS_FAILED", "SUMMARY_TRUNCATED")
    }
    if not failed:
        return set()
    rows = await db.execute(
        select(
            TaskAttempt.task_id,
            UsageReservation.state,
            UsageLedger.usage,
            UsageLedger.quality,
            TaskAttempt.error,
        )
        .select_from(TaskAttempt)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(TaskAttempt.task_id.in_(failed), UsageReservation.state != "released")
    )
    known = set()
    blocked = set()
    for key, state, usage, quality, error in rows:
        if (
            state == "settled"
            and quality == "reported"
            and usage
            and usage.get("finish_reason") == "length"
            and (error or {}).get("side_effect_state") == "none"
        ):
            known.add(failed[key])
        else:
            blocked.add(failed[key])
    return known - blocked


@dataclass(frozen=True)
class Pending:
    job: TaskDraft
    node: SummaryNode


def collect_entries(entries: list[Output]) -> Output:
    """汇编时只复用原有文字和引用，明细始终保留。"""
    refs = list(dict.fromkeys(ref for e in entries for ref in e["anchor_refs"]))
    brief = " ".join(e["summary"] for e in entries)
    if len(refs) > 50 or len(brief) > 4000:
        refs = [e["anchor_refs"][0] for e in entries]
        brief = "、".join(e["heading"] for e in entries)
    return {
        "title": "分章汇编",
        "brief": brief,
        "brief_anchor_refs": refs,
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": e["heading"][:160],
                "text": e["summary"],
                "kind": "creator_statement",
                "anchor_refs": e["anchor_refs"],
                "evidence_refs": [],
            }
            for e in entries
        ],
        "limitations": ["部分分章按顺序汇编已校验的主题与原文引用。"],
    }


def subnode(
    coverage: Coverage, parent: SummaryNode, entries: list[Output], *, root: bool
) -> SummaryNode:
    refs = {ref for entry in entries for ref in entry["anchor_refs"]}
    lines = tuple(line for line in parent.lines if str(line.anchor_id) in refs)
    if not lines or len(lines) != len(refs):
        raise ValueError("总结子窗缺少冻结引用")
    payload = summary_payload(
        coverage, ({"entries": entries, "coverage_notes": parent.payload["coverage_notes"]},)
    )
    payload["content_meta"]["scope"] = "整场" if root else "局部，禁止推断整场"
    return SummaryNode(lines, payload, root)


def resolve_node(
    coverage: Coverage,
    job: TaskDraft,
    node: SummaryNode,
    tasks: dict[str, Task],
    truncated: set[str],
    supplements: list[Output],
    depth: int = 0,
    *,
    merged_input: bool = False,
) -> Pending | Output:
    key = job.idempotency_key()
    previous = tasks.get(key)
    if previous and previous.state == "SUCCESS":
        return dict(previous.result_manifest["output"])
    entries = node.payload["timeline"]
    # 保留已创建的等待/取消/在途节点，不因布局升级换键重发。
    large = len(entries) > 3 and sum(len(line.text) for line in node.lines) > 300
    terminal = depth >= 3 or len(entries) < 2 or merged_input
    if terminal and key in truncated:
        if not node.root:
            return collect_entries(entries)
        return Pending(
            replace(
                job,
                semantic_inputs={**job.semantic_inputs, "assemble_from": key},
                external_side_effects=False,
            ),
            node,
        )
    if terminal or (key not in truncated and (previous or not large)):
        return Pending(job, node)
    width = min(3, (len(entries) + 1) // 2)
    children = []

    def child_job(index: int, child: SummaryNode) -> TaskDraft:
        return replace(
            job,
            semantic_inputs={
                **job.semantic_inputs,
                "branch": canonical_sha256(
                    {"parent": key, "index": index, "entries": child.payload["timeline"]}
                ),
            },
        )

    for i in range(0, len(entries), width):
        child = subnode(coverage, node, entries[i : i + width], root=False)
        result = resolve_node(
            coverage, child_job(i, child), child, tasks, truncated, supplements, depth + 1
        )
        if isinstance(result, Pending):
            return result
        children.append(result)
    merged = subnode(
        coverage,
        node,
        [
            {
                "heading": c["title"],
                "summary": c["brief"],
                "anchor_refs": c["brief_anchor_refs"],
                "state": "closed",
            }
            for c in children
        ],
        root=node.root,
    )
    merge_job = child_job(-1, merged)
    merge_key = merge_job.idempotency_key()
    if not node.root and (merge_key not in tasks or merge_key in truncated):
        combined = collect_entries(merged.payload["timeline"])
        combined["sections"] = [s for child in children for s in child["sections"]]
        combined["limitations"].extend(
            dict.fromkeys(note for child in children for note in child["limitations"])
        )
        return combined
    supplements.extend(children)
    return resolve_node(
        coverage, merge_job, merged, tasks, truncated, supplements, depth + 1, merged_input=True
    )
