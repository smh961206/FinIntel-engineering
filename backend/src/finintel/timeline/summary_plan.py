"""PT-010 子窗口与持久检查点。只拆未调用或已结算且明确截断的节点。"""

from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft, TaskRuntime

from .coverage import Coverage, Line
from .hierarchy import SummaryNode, next_transcript_node, node_count
from .transcript_final import summary_payload, windows

type Output = dict[str, Any]
SUMMARY_WORKFLOW = "summary-v1"


def _checkpoint_runs(task: Task) -> set[str]:
    spec = task.input_manifest.get("semantic_inputs") or {}
    if task.kind != "live.summary" or spec.get("code") != "PT-010" or not spec.get("summary_stage"):
        return set()
    workflow = (task.result_manifest or {}).get("workflows", {}).get(SUMMARY_WORKFLOW, {})
    return {
        step["run_id"]
        for step in workflow.get("steps", {}).values()
        if step.get("run_id") and step.get("digest") and step["digest"] == spec.get("digest")
    }


async def settled_failures(db: AsyncSession, tasks: list[Task]) -> tuple[set[str], set[str]]:
    """截断允许拆窗。已结算的无效分章仅可复用当前冻结证据，不能重发。"""
    truncated, invalid, _ = await summary_receipts(db, tasks)
    return truncated, invalid


async def summary_receipts(
    db: AsyncSession, tasks: list[Task]
) -> tuple[set[str], set[str], set[str]]:
    """前两项仍是可本地恢复的截断和无效结果。第三项仅含全程有真实回执的失败。"""
    failed = {
        t.id: t.idempotency_key
        for t in tasks
        if t.state == "FAILED"
        and t.control_reason
        in (
            "ANALYSIS_FAILED",
            "INVALID_ANALYSIS",
            "SUMMARY_TRUNCATED",
        )
    }
    publication = {
        t.id: t.idempotency_key
        for t in tasks
        if t.state == "FAILED" and t.control_reason == "PUBLICATION_FAILED"
    }
    waiting_unknown = {
        t.id: t.idempotency_key
        for t in tasks
        if (t.state == "RETRY_WAITING" and t.control_reason == "unknown_external_side_effect")
        or (
            t.state == "FAILED"
            and t.control_reason == "UNKNOWN_EXTERNAL_EFFECT"
            and (t.input_manifest.get("semantic_inputs") or {}).get("summary_stage")
        )
    }
    candidates = {**failed, **waiting_unknown}
    if not candidates and not publication:
        return set(), set(), set()
    staged = {
        task.id
        for task in tasks
        if (task.id in candidates or task.id in publication)
        and (task.input_manifest.get("semantic_inputs") or {}).get("summary_stage")
    }
    # 保留每笔预留参与判定。其他场景或模拟调用没有资格证明分阶段总结已真实结算。
    quality_column = case(
        (TaskAttempt.task_id.not_in(staged), UsageLedger.quality),
        (
            (AgentRun.agent_kind == "PT-010")
            & UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
            UsageLedger.quality,
        ),
    )
    # 已提交检查点后 Worker 可能丢失租约。LOST 只记录 LEASE_EXPIRED，
    # 不带 side_effect_state。后续尝试校验失败时仍要按同任务和同摘要逐笔核对。
    saved = {task.id: _checkpoint_runs(task) for task in tasks if task.id in failed}
    rows = await db.execute(
        select(
            TaskAttempt.task_id,
            UsageReservation.state,
            UsageLedger.usage,
            quality_column,
            TaskAttempt.error,
            case(
                (
                    (TaskAttempt.state == "LOST")
                    & (AgentRun.agent_kind == "PT-010")
                    & (AgentRun.state == "VALIDATED"),
                    AgentRun.id,
                )
            ).label("lost_validated_run"),
        )
        .select_from(TaskAttempt)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(TaskAttempt.task_id.in_(candidates), UsageReservation.state != "released")
    )
    summaries = {
        t.idempotency_key
        for t in tasks
        if (t.id in failed or t.id in waiting_unknown)
        and t.control_reason
        in (
            "ANALYSIS_FAILED",
            "INVALID_ANALYSIS",
            "unknown_external_side_effect",
            "UNKNOWN_EXTERNAL_EFFECT",
        )
        and t.kind == "live.summary"
        and (t.input_manifest.get("semantic_inputs", {})).get("code") == "PT-010"
    }
    invalid: set[str] = set()
    known = set()
    blocked = set()
    reconciled = set()
    for key, state, usage, quality, error, lost_run in rows:
        if key in staged and (not usage or usage.get("real_supplier_spend") is not True):
            blocked.add(candidates[key])
            continue
        if (
            lost_run is not None
            and str(lost_run) in saved.get(key, set())
            and (error or {}).get("code") == "LEASE_EXPIRED"
            and (error or {}).get("side_effect_state") in (None, "none", "confirmed")
            and state == "settled"
            and quality == "reported"
            and usage
            and usage.get("real_supplier_spend") is True
            and usage.get("finish_reason") in ("length", "stop")
        ):
            # 这只是先前已验证的页，既不能代替失败请求的结算凭据，也不需要重发。
            continue
        if (
            key in waiting_unknown
            and state == "settled"
            and quality == "reported"
            and usage
            and usage.get("finish_reason") in ("length", "stop")
        ):
            # 同一尝试中其他页面可能已正常入账。它们不能单独证明未知请求已对账，
            # 也不能阻止同一任务另有明确的 reconciled 记录时本地恢复。
            continue
        if state == "settled" and quality == "reconciled" and candidates[key] in summaries:
            # 响应丢失但费用已人工对账，不能复用不可见输出，也不再次付费；
            # 该总结节点使用当前冻结、已校验的子摘要或时间轴主题和原文摘录。
            invalid.add(candidates[key])
            reconciled.add(candidates[key])
            continue
        if (
            state == "settled"
            and quality == "reported"
            and usage
            and usage.get("finish_reason") in ("length", "stop")
            # 供应商已返回且账本已结算时，运行时会保守记为 confirmed。
            # 这仍证明最后响应可见、费用已知，不能因此把可恢复的截断或
            # 无效分章永久卡住。unknown/reserved 等未核实状态继续阻止恢复。
            and (error or {}).get("side_effect_state") in ("none", "confirmed")
        ):
            if key not in failed:
                blocked.add(candidates[key])
            elif usage["finish_reason"] == "length":
                known.add(failed[key])
            elif failed[key] in summaries:
                invalid.add(failed[key])
            else:
                blocked.add(failed[key])
        else:
            blocked.add(candidates[key])
    for task in tasks:
        if (
            task.id in waiting_unknown
            and task.idempotency_key in invalid
            and (task.input_manifest.get("semantic_inputs") or {}).get("summary_stage")
            and await TaskRuntime.reconciliation_required(db, task)
        ):
            # 不能用更早尝试的对账记录证明最后一次未知请求已结清。
            blocked.add(task.idempotency_key)
    if publication:
        publication_rows = (
            await db.execute(
                select(
                    TaskAttempt.task_id,
                    TaskAttempt.attempt_no,
                    AgentRun.state,
                    UsageReservation.state,
                    quality_column,
                )
                .select_from(TaskAttempt)
                .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
                .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
                .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                .where(TaskAttempt.task_id.in_(publication), UsageReservation.state != "released")
            )
        ).all()
        by_task: dict[Any, list[Any]] = {}
        for row in publication_rows:
            by_task.setdefault(row[0], []).append(row)
        for publication_id, publication_key in publication.items():
            entries = by_task.get(publication_id, [])
            latest_no = max((row[1] for row in entries), default=0)
            if (
                entries
                and all(row[3] == "settled" and row[4] == "reported" for row in entries)
                and any(row[1] == latest_no and row[2] == "VALIDATED" for row in entries)
            ):
                invalid.add(str(publication_key))
    # 同一任务可能先因 length 截断，再在唯一一次修复中返回无效 JSON/引用。
    # 最终 stop 已证明本轮响应不可用，优先按无效分章本地摘录；不能同时
    # 留在 truncated 与 invalid 两个集合里互相抵消。
    reported = ((known | invalid) & set(failed.values())) - blocked - reconciled
    return known - blocked - invalid, invalid - blocked, reported


@dataclass(frozen=True)
class Pending:
    job: TaskDraft
    node: SummaryNode


CHAPTER_REQUIREMENTS = (
    "本次只生成一个分章节点，不是整篇综述或详述。只输出 title、brief 和 sections："
    "title 用简短主题名，brief 用不超过80字说明本页主线。允许把同一主题的多个 "
    "timeline 条目合并在一个 section，也可拆成多个 section；但每条 timeline 至少有一个 "
    "anchor_refs 被 sections 合计引用，不得为了精简省略任何条目。每个 text 不超过150字，"
    "不扩写、不生成综述、补充或详述长段落。仍须按 output 契约完整填写字段。"
)


def chapter_payload(payload: Output) -> Output:
    """叶子分章只做提词，把长文预算留给最终综述、补充与详述。"""
    return {**payload, "requirements": CHAPTER_REQUIREMENTS}


def leaf_needs_prepartition(node: SummaryNode) -> bool:
    """多主题叶子在首次调用前按输出体量拆窗，避免先付费得到截断。"""
    entries = node.payload["timeline"]
    return len(entries) >= 2 and sum(len(line.text) for line in node.lines) > 300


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


def collect_transcript(lines: tuple[Line, ...]) -> Output:
    """模型未产出时保留真实正文，不能把输入占位说明当成逐字稿摘要。"""
    refs = [str(line.anchor_id) for line in lines]
    text = "".join(str(line.text) for line in lines).strip() or "原文摘录"
    excerpt = text[:3900]
    return {
        "title": "逐字稿摘录",
        "brief": f"模型总结未完成，以下按原文顺序保留逐字稿：{excerpt}",
        "brief_anchor_refs": refs[:1],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "逐字稿原文",
                "text": text[:20000],
                "kind": "creator_statement",
                "anchor_refs": refs,
                "evidence_refs": [],
            }
        ],
        "limitations": ["模型总结未完成，仅保留已校对逐字稿原文摘录。"],
    }


def subnode(
    coverage: Coverage, parent: SummaryNode, entries: list[Output], *, root: bool
) -> SummaryNode:
    refs = {ref for entry in entries for ref in entry["anchor_refs"]}
    lines = tuple(line for line in parent.lines if str(line.anchor_id) in refs)
    if not lines or len(lines) != len(refs):
        raise ValueError("总结子窗缺少冻结引用")
    payload = summary_payload(
        coverage,
        ({"entries": entries, "coverage_notes": parent.payload["coverage_notes"]},),
        lines,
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
    invalid: set[str] | None = None,
    used_runs: list[str] | None = None,
) -> Pending | Output:
    key = job.idempotency_key()
    previous = tasks.get(key)
    if previous and previous.state == "SUCCESS":
        if used_runs is not None:
            run_id = previous.result_manifest.get("run_id")
            if run_id:
                used_runs.append(str(run_id))
        return dict(previous.result_manifest["output"])
    if not node.root and "edition" not in node.payload:
        node = replace(node, payload=chapter_payload(node.payload))
    entries = node.payload["timeline"]
    if (
        invalid
        and key in invalid
        and previous
        and previous.state == "FAILED"
        and not node.root
        and "edition" not in node.payload
    ):
        # 只引用当前节点已校验的主题或子摘要，不读取失败响应，不改写历史任务。
        chapter = collect_entries(entries)
        chapter["limitations"].append("分章生成未通过校验，已沿用对应的时间轴主题和原文引用。")
        return chapter
    # 保留已创建的等待/取消/在途节点，不因布局升级换键重发。
    large = leaf_needs_prepartition(node)
    terminal = depth >= 3 or len(entries) < 2 or merged_input
    if terminal and key in truncated:
        if not node.root:
            if node.payload.get("transcript_only") or (
                isinstance(node.payload.get("content_meta"), dict)
                and node.payload["content_meta"].get("transcript_only") is True
            ):
                return collect_transcript(node.lines)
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
            coverage,
            child_job(i, child),
            child,
            tasks,
            truncated,
            supplements,
            depth + 1,
            invalid=invalid,
            used_runs=used_runs,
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
        coverage,
        merge_job,
        merged,
        tasks,
        truncated,
        supplements,
        depth + 1,
        merged_input=True,
        invalid=invalid,
        used_runs=used_runs,
    )


@dataclass(frozen=True)
class TranscriptStep:
    """逐任务下播总结当前应执行的节点及已经核验的来源运行。"""

    job: TaskDraft
    node: SummaryNode
    chapters: tuple[Output, ...]
    source_runs: tuple[str, ...]
    pending: bool = False
    parallel_leaf: bool = False


async def recoverable_transcript_jobs(
    db: AsyncSession,
    jobs: list[TaskDraft],
    tasks: dict[str, Task],
) -> list[TaskDraft]:
    """替换已证明未发送的计划异常或取消，保留原任务作为不可变证据。"""

    candidates = {}
    for job in jobs:
        previous = tasks.get(job.idempotency_key())
        if previous is None:
            continue
        failure = (previous.result_manifest or {}).get("failure")
        reason = str(failure.get("reason", "")) if isinstance(failure, dict) else ""
        planning_error = (
            previous.state == "FAILED"
            and previous.control_reason == "EXECUTION_EXCEPTION"
            and reason.startswith("NameError:")
            and "source_runs" in reason
        )
        # 扫描仍要求完全相同的当前节点，说明输入没有更新；没有运行或预留的
        # input_superseded 只可能是执行端与扫描端的旧版本不一致留下的锁死记录。
        stale_cancel = (
            previous.state == "CANCELLED" and previous.control_reason == "input_superseded"
        )
        if planning_error or stale_cancel:
            candidates[job.idempotency_key()] = previous.id
    if not candidates:
        return jobs
    # 按页查询而非每个计划节点开两次查询。保留第二次独立核验，覆盖晚到的费用。
    runs = select(TaskAttempt.task_id).join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
    ids = set(candidates.values())
    ids.difference_update(await db.scalars(runs.where(TaskAttempt.task_id.in_(ids))))
    if ids:
        reservations = runs.join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        ids.difference_update(await db.scalars(reservations.where(TaskAttempt.task_id.in_(ids))))
    recovered: list[TaskDraft] = []
    for job in jobs:
        if candidates.get(job.idempotency_key()) not in ids:
            recovered.append(job)
            continue
        previous = tasks[job.idempotency_key()]
        recovered.append(
            replace(
                job,
                rerun_generation=job.rerun_generation + 1,
                semantic_inputs={
                    **job.semantic_inputs,
                    "recovered_from_task_id": str(previous.id),
                },
            )
        )
    return recovered


def plan_transcript_tasks(
    coverage: Coverage,
    jobs: list[TaskDraft],
    tasks: dict[str, Task],
    truncated: set[str],
    invalid: set[str],
) -> TranscriptStep | None:
    """只按最终逐字稿推进总结树，并保留已确认产出节点及其运行来源。"""

    pages = windows(coverage)
    expected = node_count(len(pages))
    if len(jobs) < expected:
        raise ValueError("下播总结任务计划不完整")
    saved: list[Output] = []
    supplements: list[Output] = []
    source_runs: list[str] = []
    while len(saved) < expected:
        node = next_transcript_node(coverage, tuple(saved))
        job = jobs[len(saved)]
        if node.root:
            return TranscriptStep(
                job,
                node,
                tuple(saved[: len(pages)]),
                tuple(source_runs),
            )
        found: list[str] = []
        result = resolve_node(
            coverage,
            job,
            node,
            tasks,
            truncated,
            supplements,
            merged_input=len(saved) >= len(pages),
            invalid=invalid,
            used_runs=found,
        )
        if isinstance(result, Pending):
            return TranscriptStep(
                result.job,
                result.node,
                tuple(saved[: len(pages)]),
                tuple(source_runs),
                pending=True,
                parallel_leaf=len(saved) < len(pages),
            )
        # 只有完整闭合的步骤才登记来源；仍待子节点的成功尝试不提前混入。
        source_runs.extend(found)
        saved.append(result)
    return None
