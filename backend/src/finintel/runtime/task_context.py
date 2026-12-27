"""任务中心只读展示；只提取明确允许展示的业务字段。"""

import re
from typing import Literal, cast
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Subquery

from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    Content,
    Creator,
    Document,
    DocumentVersion,
    FinancialEntity,
    LiveSession,
    PlatformAccount,
    ProviderConfig,
    SearchChunk,
    Task,
    TaskAttempt,
    TimelineEntry,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
    VersionInput,
)
from finintel.history import visible
from finintel.live_health import WINDOW_SIZE
from finintel.runtime.ledger_usage import (
    cost_columns,
    cost_sources,
    ledger_audio_seconds,
    ledger_source,
    ledger_tokens,
    reservation_runs,
)
from finintel.runtime.models import (
    CorrectionSource,
    TaskBill,
    TaskContext,
    TaskCorrectionEdit,
    TaskResultDetail,
    TaskResultSection,
    TaskReviewDetail,
)
from finintel.search import contains, label_selected
from finintel.summary_phases import (
    EDITIONS,
    LIVE_EXCERPT_HEADING,
    LOCAL_ASSEMBLY_NOTE,
    LOCAL_CHAPTER_NOTE,
    PROFILE_PHASES,
)
from finintel.transcription.provenance import correction_source


def context_query() -> Select[UUID, str, str, UUID, str]:
    return (
        select(
            Content.id,
            func.coalesce(func.nullif(LiveSession.platform_title, ""), Content.title),
            Creator.name,
            LiveSession.id,
            PlatformAccount.platform,
        )
        .join(Creator, Creator.id == Content.creator_id)
        .outerjoin(LiveSession, LiveSession.content_id == Content.id)
        .outerjoin(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
    )


def context_search(term: str) -> ColumnElement[bool]:
    options = [
        contains(func.coalesce(func.nullif(LiveSession.platform_title, ""), Content.title), term),
        contains(Creator.name, term),
    ]
    if label_selected(term, "抖音", "douyin"):
        options.append(PlatformAccount.platform == "douyin")
    if label_selected(term, "B站", "bilibili"):
        options.append(PlatformAccount.platform == "bilibili")
    return context_query().where(Content.id == Task.content_id, or_(*options)).exists()


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _offset(ms: int) -> str:
    hours, remainder = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = f".{ms % 1000:03d}" if ms % 1000 else ""
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{fraction}"


def _segment_id(task: Task) -> UUID | None:
    data = _mapping(task.input_manifest.get("semantic_inputs"))
    if task.kind == "live_segment.correct":
        spec = _mapping(data.get("correction")) or data
    elif task.kind == "live_segment.classify_entities":
        spec = _mapping(data.get("sample"))
    else:
        return None
    value = spec.get("segment_id")
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def task_sequence(task: Task, segment: TranscriptSegment | None = None) -> int | None:
    if segment is not None and task.content_id and segment.content_id == task.content_id:
        return _number(segment.sequence_no)
    data = _mapping(task.input_manifest.get("semantic_inputs"))
    if task.kind == "live_segment.asr":
        return _number(data.get("sequence_no"))
    if task.kind == "transcript.reading_layout":
        window = _number(data.get("window"))
        return None if window is None else window * WINDOW_SIZE
    return None


def playback_start_ms(task: Task, segment: TranscriptSegment | None) -> int | None:
    if segment is not None and task.content_id and segment.content_id == task.content_id:
        return _number(segment.start_ms)
    if task.kind == "live_segment.asr":
        data = _mapping(task.input_manifest.get("semantic_inputs"))
        audio = _mapping(data.get("audio"))
        if _number(data.get("sequence_no")) is not None and _number(audio.get("sample_count")):
            return _number(audio.get("start_ms"))
    return None


def _uuid_text(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _page_source(
    step: dict[str, object], digest: object, expected: str | None = None
) -> str | None:
    """空字符串表示模型页，None 表示缺少可用的分章凭据。"""
    if not _plain(digest) or step.get("digest") != digest:
        return None
    output = _mapping(step.get("output"))
    sections = output.get("sections")
    if not isinstance(sections, list) or not sections:
        return None
    refs: set[str] = set()
    for item in sections:
        row = _mapping(item)
        anchors = row.get("anchor_refs")
        if not (
            _plain(row.get("text"))
            and isinstance(anchors, list)
            and anchors
            and all(_uuid_text(a) for a in anchors)
        ):
            return None
        refs.update(anchors)
    if expected is not None:
        from finintel.ai.resources import canonical_sha256

        if canonical_sha256(sorted(refs)) != expected:
            return None
    brief = output.get("brief_anchor_refs")
    if brief is not None and not (
        isinstance(brief, list) and brief and all(isinstance(a, str) and a in refs for a in brief)
    ):
        return None
    run = _uuid_text(step.get("run_id"))
    if "local_anchor_refs" in step or "model_failure" in step or (run and step.get("local")):
        local = step.get("local_anchor_refs")
        if not (
            run
            and step.get("local") is True
            and step.get("model_failure") == "uncited_chapter_anchors"
            and isinstance(local, list)
            and local
            and all(isinstance(a, str) and a in refs for a in local)
            and len(set(local)) == len(local)
        ):
            return None
        # 补引只追加独立的原文小节。标记与实际小节冲突时不能报成整页本地。
        local_refs = set(local)
        found: set[str] = set()
        for section in sections:
            anchors = set(section["anchor_refs"])
            if anchors & local_refs:
                if section.get("heading") != "逐字稿原文" or not anchors <= local_refs:
                    return None
                found.update(anchors)
            elif found:
                return None
        if found != local_refs:
            return None
        return "本地摘录" if local_refs == refs else "本地补引"
    if step.get("local") is True and not step.get("run_id"):
        return "本地摘录"
    return "" if run else None


def _chapter_hashes(plan: object, digest: object) -> list[str] | None:
    data = _mapping(plan)
    hashes = data.get("anchor_hashes")
    if (
        not _plain(digest)
        or data.get("digest") != digest
        or not isinstance(hashes, list)
        or not hashes
        or _number(data.get("page_count")) != len(hashes)
        or not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
        or len(set(hashes)) != len(hashes)
    ):
        return None
    return hashes


def _source_label(pages: list[int], label: str) -> str:
    which = "、".join(map(str, sorted(pages)[:3]))
    suffix = f"等 {len(pages)} 页" if len(pages) > 3 else ""
    return f"第 {which} 页{suffix}使用{label}"


def chapter_scope(task: Task, *, delivered: bool) -> str:
    """只有冻结分页计划或由正式报告逐页核实的历史交付，才能提供分母。"""
    spec = _mapping(task.input_manifest.get("semantic_inputs"))
    digest = spec.get("digest")
    result = task.result_manifest
    workflow = _mapping(_mapping(result.get("workflows")).get("summary-v1"))
    hashes = _chapter_hashes(result.get("chapter_plan"), digest)
    pages: dict[int, str] = {}
    page_keys = 0
    for key, value in _mapping(workflow.get("steps")).items():
        if not key.startswith("chapter_page:"):
            continue
        page_keys += 1
        match = re.fullmatch(r"chapter_page:(0|[1-9][0-9]{0,6})", key)
        if not match:
            continue
        index = int(match[1])
        if hashes and index >= len(hashes):
            continue
        source = _page_source(_mapping(value), digest, hashes[index] if hashes else None)
        if source is not None:
            pages[index] = source
    count = len(pages)
    total = len(hashes) if hashes else None
    # delivered 只来自 task_delivery 对同场、同输入已发布报告及全部引用的核对。
    if (
        delivered
        and task.state == "PARTIAL_SUCCESS"
        and "chapter_plan" not in result
        and count
        and spec.get("recovered_from_task_id")
    ):
        total = count
    source_id = spec.get("recovered_from_task_id")
    if count == total and (
        (task.state != "SUCCESS" and not delivered)
        or (
            source_id is not None
            and (
                not _uuid_text(source_id)
                or source_id != result.get("source_task_id")
                or task.input_manifest.get("external_side_effects") is not False
            )
        )
        or page_keys != count
        or set(pages) != set(range(count))
        or workflow.get("inflight") != []
        or result.get("next_request")
        or not result.get("chapters")
    ):
        total = None
    number = f"{count}/{total}" if total else str(count)
    labels = [f"分章整理 · 已处理 {number} 页"]
    for label in ("本地摘录", "本地补引"):
        selected = [i + 1 for i, source in pages.items() if source == label]
        if selected:
            labels.append(label if len(selected) == count else _source_label(selected, label))
    return " · ".join(labels)


def task_scope(
    task: Task, segment: TranscriptSegment | None = None, *, delivered: bool = False
) -> str | None:
    data = _mapping(task.input_manifest.get("semantic_inputs"))
    if segment is not None and segment.content_id == task.content_id:
        return (
            f"第 {segment.part_no} 段 · 分片 #{segment.sequence_no} · "
            f"{_offset(segment.start_ms)}–{_offset(segment.end_ms)}"
        )
    if task.kind == "live_segment.asr":
        sequence = _number(data.get("sequence_no"))
        audio = _mapping(data.get("audio"))
        start = _number(audio.get("start_ms"))
        samples = _number(audio.get("sample_count"))
        if sequence is not None and start is not None and samples:
            return f"分片 #{sequence} · {_offset(start)}–{_offset(start + (samples + 15) // 16)}"
        if sequence is not None:
            return f"分片 #{sequence}"
    if task.kind == "runtime.fake":
        mode = task.input_manifest.get("fake_mode")
        modes = {
            "success": "正常完成",
            "partial_success": "输入缺失",
            "transient_failure": "临时失败",
            "terminal_failure": "最终失败",
        }
        if isinstance(mode, str) and mode in modes:
            return f"模拟场景 · {modes[mode]}"
    if task.kind == "ai.fake":
        scenario = data.get("scenario")
        scenarios = {
            "success": "成功并结算费用",
            "budget_exhausted": "预算耗尽",
            "unknown_cost": "未知费用",
        }
        if isinstance(scenario, str) and scenario in scenarios:
            return f"模拟场景 · {scenarios[scenario]}"
    if task.kind == "transcript.reading_layout":
        part, window = _number(data.get("part_no")), _number(data.get("window"))
        if part is not None and window is not None:
            return f"第 {part} 段 · 逐字稿分段批次 #{window}"
    if task.kind == "live.summary":
        recovery = (
            bool(data.get("recovered_from_task_id"))
            and task.input_manifest.get("external_side_effects") is False
        )
        key = data.get("request_key")
        if data.get("summary_stage") == "chapters" and task.result_manifest.get("chapters"):
            return chapter_scope(task, delivered=delivered)
        if isinstance(key, str) and not recovery:
            parts = key.split(":")
            if parts[-1].isdigit():
                index = int(parts[-1]) + 1
                if parts[0] == "chapter_page":
                    workflows = _mapping(task.result_manifest.get("workflows"))
                    steps = _mapping(_mapping(workflows.get("summary-v1")).get("steps"))
                    source = _page_source(_mapping(steps.get(key)), data.get("digest"))
                    return f"{PROFILE_PHASES['chapter_page']} · 第 {index} 页" + (
                        f" · {source}" if source else ""
                    )
                if parts[0] == "chapter_merge" and len(parts) == 3:
                    return f"{PROFILE_PHASES['chapter_merge']} · 第 {parts[1]} 层 · 第 {index} 组"
                if parts[0] == "detail":
                    return f"{PROFILE_PHASES['detail']} · 第 {index} 组" + (
                        " · 汇编与发布" if task.result_manifest.get("result_version_ids") else ""
                    )
        if data.get("summary_stage") == "chapters":
            return chapter_scope(task, delivered=delivered)
        if recovery and data.get("summary_stage") in ("overview", "detail"):
            return "已核验分章 · 本地汇编与发布"
        if data.get("summary_stage") == "regenerate":
            return "复用已核验分章 · 重新生成概览与详述"
        return summary_scope(data)
    if task.kind == "live.partial_report":
        return "当前已取得内容"
    return None


def summary_scope(data: dict[str, object]) -> str | None:
    if data.get("summary_stage") == "overview":
        return PROFILE_PHASES["overview"]
    if data.get("summary_stage") == "detail":
        return f"{PROFILE_PHASES['detail']} · 汇编与发布"
    code = data.get("code")
    page = _number(data.get("page"))
    edition = data.get("edition")
    if code == "PT-004" and isinstance(data.get("assemble_timeline"), str):
        return "整场 · 最终大主题时间轴"
    if code == "PT-004" and page is not None:
        return f"时间轴重建批次 #{page}"
    if code != "PT-010" or page is None:
        return None
    if isinstance(edition, str) and edition in EDITIONS:
        compact = " · 精简" if data.get("compact") is True else ""
        return f"整场 · {edition}{compact}"
    if isinstance(data.get("assemble_from"), str) and data.get("assemble_from"):
        return "整场 · 分章汇编"
    if isinstance(data.get("branch"), str) and data.get("branch"):
        return f"第 {page} 页 · 分章片段"
    return f"第 {page} 页 · 分章"


def task_display_reason(task: Task) -> str | None:
    """列表和详情共用固定原因码。历史错误正文可能含敏感信息，不直接返回。"""
    code = task.control_reason
    if task.state != "FAILED":
        return code
    failure = _mapping(_mapping(task.result_manifest).get("failure"))
    reason = failure.get("reason")
    if failure.get("code") != code or not isinstance(reason, str):
        return code
    if (
        task.kind == "transcript.reading_layout"
        and code == "EXECUTION_EXCEPTION"
        and reason == "ValueError: 语义分段源版本或音频缺口已变化"
    ):
        return "READING_LAYOUT_INPUT_CHANGED"
    if (
        task.kind == "live.summary"
        and code == "ANALYSIS_FAILED"
        and reason.startswith("uncited_chapter_anchors@sections:")
    ):
        return "SUMMARY_CITATIONS_MISSING"
    return code


def result_summary(task: Task, *, delivered: bool = False) -> str | None:
    manifest = task.result_manifest
    if delivered or task.state == "SUCCESS":
        if task.kind == "live_segment.asr" and manifest.get("empty_recovery") == "still_empty":
            return "识别已完成，增益重试后仍无文字"
        review = task_review_detail(task, detail=True)
        if review is not None:
            if review.baseline.cost_unknown or review.candidate.cost_unknown:
                return "评测费用待对账"
            if not review.baseline.valid or not review.candidate.valid:
                return "评测已完成，校验未通过"
            return "评测已完成，校验通过" if review.safe_to_review else "评测已完成，缺少复核样本"
    if task.kind == "live_segment.correct":
        count = _number(manifest.get("accepted_edits"))
        if count is not None:
            return f"采纳 {count} 处校对修改"
    if task.kind == "live_segment.classify_entities":
        entities = manifest.get("entity_ids")
        if isinstance(entities, list) and all(isinstance(value, str) for value in entities):
            return f"{len(entities)} 个实体提及"
    if task.kind == "transcript.reading_layout":
        if manifest.get("empty") is True:
            return "本次没有需要处理的目标内容"
        if manifest.get("reading_mode") == "settled_fallback":
            return "已按原文句末和中断位置补充分段，未再次调用模型"
        if manifest.get("reading_mode") == "deterministic":
            return "按原文边界分段，无需调用模型"
    return None


def task_review_detail(task: Task, *, detail: bool) -> TaskReviewDetail | None:
    """仅在详情返回已通过模型校验的 A/B 评测报告，列表继续使用轻量登记状态。"""
    if not detail or not (task.kind == "prompt.test" or task.kind.startswith("prompt.test.")):
        return None
    report = task.result_manifest.get("prompt_review")
    if not isinstance(report, dict):
        return None
    try:
        return TaskReviewDetail.model_validate(report)
    except ValueError:
        return None


_TEXT_RESULTS = {
    "live_segment.asr": ("raw_asr", "raw_asr.v1"),
    "live_segment.correct": ("transcript", "transcript-correction.v1"),
    "live.partial_report": ("report", "live-partial-offline-v1"),
}
_SUMMARY_SCHEMA = "transcript_final_v1"
_PREVIEW_LENGTH = 160
_MAX_SUMMARY_SECTIONS = 80


def _text_result_id(task: Task) -> UUID | None:
    ids = task.result_manifest.get("result_version_ids")
    if task.kind not in _TEXT_RESULTS or not isinstance(ids, list) or len(ids) != 1:
        return None
    try:
        return UUID(ids[0]) if isinstance(ids[0], str) else None
    except ValueError:
        return None


def _correction_edits(value: object) -> list[TaskCorrectionEdit] | None:
    if not isinstance(value, list):
        return None
    edits = []
    for item in value:
        fields = _mapping(item)
        original, replacement, reason = (
            fields.get(key) for key in ("original", "replacement", "reason")
        )
        if (
            not isinstance(original, str)
            or not isinstance(replacement, str)
            or not isinstance(reason, str)
        ):
            return None
        edits.append(TaskCorrectionEdit(original=original, replacement=replacement, reason=reason))
    return edits


def _preview(body: str) -> str | None:
    if not body.strip():
        return None
    return body[:_PREVIEW_LENGTH] + ("…" if len(body) > _PREVIEW_LENGTH else "")


def _basis_points(value: object) -> str | None:
    if type(value) is not int or value < 0:
        return None
    return f"{value // 100}.{value % 100:02d}%"


def _coverage_summary(value: object) -> str:
    """将已冻结的覆盖快照转成用户可读的覆盖情况，数字只由 Python 计算。"""

    coverage = _mapping(value)
    parts: list[str] = []
    for key, label in (
        ("transcribed_bps", "转录覆盖"),
        ("corrected_bps", "校对覆盖"),
    ):
        percent = _basis_points(coverage.get(key))
        if percent is not None:
            parts.append(f"{label} {percent}")
    if coverage.get("duration_ms") is None:
        parts.append("总时长未知")
    gaps = coverage.get("gaps")
    if isinstance(gaps, list) and gaps:
        parts.append(f"存在 {len(gaps)} 条缺失记录")
    return "；".join(parts) or "覆盖范围未知"


async def read_auxiliary_results(
    db: AsyncSession, tasks: list[Task], *, detail: bool
) -> dict[UUID, tuple[str | None, TaskResultDetail | None, str | None]]:
    """阶段报告和报告索引只展示冻结产物、覆盖与来源计数，不提供正式结果定位。"""

    report_ids = {
        task.id: _text_result_id(task) for task in tasks if task.kind == "live.partial_report"
    }
    report_versions = {
        version_id: task_id for task_id, version_id in report_ids.items() if version_id is not None
    }
    rows = {}
    if report_versions:
        for row in await db.execute(
            select(
                DocumentVersion.id,
                Document.content_id,
                Document.kind,
                DocumentVersion.schema_version,
                DocumentVersion.body,
                DocumentVersion.payload,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(set(report_versions)))
        ):
            rows[row[0]] = row
    index_specs: dict[UUID, tuple[UUID, str, str]] = {}
    for task in tasks:
        if task.kind != "live.partial_report.index":
            continue
        manifest = _mapping(task.result_manifest)
        data = _mapping(task.input_manifest.get("semantic_inputs"))
        version_id, revision = data.get("version_id"), data.get("index_revision")
        try:
            parsed = UUID(version_id) if isinstance(version_id, str) else None
        except ValueError:
            parsed = None
        if (
            parsed is not None
            and isinstance(revision, str)
            and manifest.get("version_id") == version_id
            and manifest.get("index_revision") == revision
            and _number(manifest.get("chunk_count")) is not None
        ):
            index_specs[task.id] = (parsed, revision, str(task.content_id or ""))
    index_versions: dict[UUID, tuple[int, UUID | None]] = {}
    chunk_counts: dict[tuple[UUID, str], tuple[int, int]] = {}
    if index_specs:
        ids = {value[0] for value in index_specs.values()}
        for version_id, revision, content_id in await db.execute(
            select(DocumentVersion.id, DocumentVersion.revision, Document.content_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(ids))
        ):
            index_versions[version_id] = (revision, content_id)
        for version_id, revision, total, linked in await db.execute(
            select(
                SearchChunk.version_id,
                SearchChunk.index_revision,
                func.count(SearchChunk.id),
                func.count(SearchChunk.anchor_id),
            )
            .where(SearchChunk.version_id.in_(ids))
            .group_by(SearchChunk.version_id, SearchChunk.index_revision)
        ):
            chunk_counts[(version_id, revision)] = (int(total), int(linked))
    results: dict[UUID, tuple[str | None, TaskResultDetail | None, str | None]] = {}
    for task in tasks:
        report_version_id = report_ids.get(task.id)
        if report_version_id is not None:
            report_row = rows.get(report_version_id)
            if (
                report_row is None
                or task.content_id is None
                or report_row[1] != task.content_id
                or (report_row[2], report_row[3]) != ("report", "live-partial-offline-v1")
            ):
                continue
            payload = _mapping(report_row[5])
            report = _mapping(payload.get("report"))
            title = _plain(report.get("title")) or "阶段报告"
            preview = _plain(report.get("brief")) or title
            coverage = _coverage_summary(payload.get("coverage"))
            results[task.id] = (
                preview,
                TaskResultDetail(
                    version_id=report_row[0],
                    text=report_row[4],
                    source_text=None,
                    edits=None,
                    title=title,
                    brief=coverage,
                )
                if detail
                else None,
                None,
            )
        elif task.id in index_specs:
            index_version_id, index_revision, index_content_id = index_specs[task.id]
            index_row = index_versions.get(index_version_id)
            if index_row is None or index_row[1] is None or str(index_row[1]) != index_content_id:
                continue
            total, linked = chunk_counts.get((index_version_id, index_revision), (0, 0))
            brief = f"已建立 {total} 个分块，其中 {linked} 个关联原文"
            source = f"第 {index_row[0]} 版阶段报告"
            results[task.id] = (
                brief,
                TaskResultDetail(
                    version_id=index_version_id,
                    text=f"{brief}。索引来源：{source}。",
                    source_text=None,
                    edits=None,
                    title="报告索引",
                    brief=brief,
                    sections=[TaskResultSection(heading="索引来源", text=source)],
                )
                if detail
                else None,
                source,
            )
    return results


def _plain(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _summary_brief(value: object) -> str | None:
    if isinstance(value, str):
        return _plain(value)
    return _plain(_mapping(value).get("text"))


def summary_from_output(
    output: object,
) -> tuple[str | None, str | None, list[TaskResultSection]] | None:
    data = _mapping(output)
    entries = data.get("entries")
    if isinstance(entries, list) and "title" not in data:
        sections: list[TaskResultSection] = []
        for item in entries[:_MAX_SUMMARY_SECTIONS]:
            row = _mapping(item)
            heading, text = _plain(row.get("heading")), _plain(row.get("summary"))
            if heading and text:
                sections.append(TaskResultSection(heading=heading, text=text))
        if not sections:
            return None
        # 首条可能是逐字稿摘录，不能重复用作整场摘要。
        return f"重建 {len(sections)} 个主题", None, sections
    title = _plain(data.get("title"))
    brief = _summary_brief(data.get("brief"))
    sections = []
    raw_sections = data.get("sections")
    if isinstance(raw_sections, list):
        for item in raw_sections[:_MAX_SUMMARY_SECTIONS]:
            row = _mapping(item)
            heading, text = _plain(row.get("heading")), _plain(row.get("text"))
            if heading and text:
                sections.append(TaskResultSection(heading=heading, text=text))
    if title is None and brief is None and not sections:
        return None
    return title, brief, sections


def summary_from_view(
    view: object, content_id: UUID
) -> tuple[str | None, str | None, list[TaskResultSection]] | None:
    data = _mapping(view)
    view_content = data.get("content_id")
    if view_content is not None and str(view_content) != str(content_id):
        return None
    return summary_from_output(
        {"title": data.get("title"), "brief": data.get("brief"), "sections": data.get("sections")}
    )


def format_summary_text(
    title: str | None, brief: str | None, sections: list[TaskResultSection]
) -> str:
    parts = [part for part in (title, brief) if part]
    parts.extend(f"{section.heading}\n{section.text}" for section in sections)
    return "\n\n".join(parts)


def _summary_version_id(task: Task) -> UUID | None:
    ids = task.result_manifest.get("result_version_ids")
    if task.kind != "live.summary" or not isinstance(ids, list) or len(ids) != 1:
        return None
    try:
        return UUID(ids[0]) if isinstance(ids[0], str) else None
    except ValueError:
        return None


def _summary_detail(
    version_id: UUID | None,
    parsed: tuple[str | None, str | None, list[TaskResultSection]],
) -> TaskResultDetail:
    title, brief, sections = parsed
    return TaskResultDetail(
        version_id=version_id,
        text=format_summary_text(title, brief, sections),
        source_text=None,
        edits=None,
        title=title,
        brief=brief,
        sections=sections or None,
    )


async def read_text_results(
    db: AsyncSession, tasks: list[Task], *, detail: bool
) -> dict[UUID, tuple[str | None, TaskResultDetail | None, CorrectionSource | None]]:
    result_ids = {task.id: _text_result_id(task) for task in tasks}
    ids = {key for key in result_ids.values() if key is not None}
    if not ids:
        return {}
    body = DocumentVersion.body if detail else func.left(DocumentVersion.body, _PREVIEW_LENGTH + 1)
    rows = await db.execute(
        select(
            DocumentVersion.id,
            Document.content_id,
            Document.kind,
            DocumentVersion.schema_version,
            body,
            correction_source(DocumentVersion, Document),
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.id.in_(ids))
    )
    versions = {row[0]: row for row in rows}
    results = {}
    for task in tasks:
        key = result_ids[task.id]
        row = versions.get(key) if key is not None else None
        if row is None or row[1] != task.content_id or task.content_id is None:
            continue
        if (row[2], row[3]) != _TEXT_RESULTS.get(task.kind):
            continue
        text = row[4]
        output = None
        if detail:
            source = None
            edits = None
            if task.kind == "live_segment.correct":
                assert key is not None
                raw_rows = await db.scalars(
                    select(DocumentVersion.body)
                    .join(VersionInput, VersionInput.input_version_id == DocumentVersion.id)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(
                        VersionInput.version_id == key,
                        VersionInput.role == "raw_asr",
                        Document.content_id == task.content_id,
                        Document.kind == "raw_asr",
                        DocumentVersion.schema_version == "raw_asr.v1",
                    )
                    .limit(2)
                )
                raw = list(raw_rows)
                source = raw[0] if len(raw) == 1 else None
                payload = await db.scalar(
                    select(DocumentVersion.payload["segment"]["edits"]).where(
                        DocumentVersion.id == key
                    )
                )
                edits = _correction_edits(payload)
            output = TaskResultDetail(version_id=row[0], text=text, source_text=source, edits=edits)
        results[task.id] = (
            _preview(text),
            output,
            cast(CorrectionSource, row[5]) if task.kind == "live_segment.correct" else None,
        )
    return results


def partial_summary_scope(limitations: object, coverage_partial: object) -> str | None:
    """材料覆盖和生成方式分别取自本次任务的冻结报告，不能从当前直播状态推断。"""
    labels = []
    if isinstance(limitations, list):
        if LOCAL_CHAPTER_NOTE in limitations:
            labels.append("部分分章使用本地摘录")
        if LOCAL_ASSEMBLY_NOTE in limitations:
            labels.append("按已核验分章本地汇编")
    if coverage_partial is True:
        labels.append("材料覆盖不完整")
    return " · ".join(labels) or None


async def read_summary_results(
    db: AsyncSession, tasks: list[Task], *, detail: bool
) -> dict[UUID, tuple[str | None, str | None, TaskResultDetail | None, str | None]]:
    published: dict[UUID, UUID] = {}
    parsed_outputs: dict[UUID, tuple[str | None, str | None, list[TaskResultSection]]] = {}
    for task in tasks:
        if task.kind != "live.summary" or task.content_id is None:
            continue
        version_id = _summary_version_id(task)
        if version_id is not None:
            published[task.id] = version_id
            continue
        if task.state not in ("SUCCESS", "PARTIAL_SUCCESS"):
            continue
        parsed = summary_from_output(task.result_manifest.get("output"))
        if parsed is not None:
            parsed_outputs[task.id] = parsed
    views: dict[UUID, tuple[UUID | None, str, str, object, object, object]] = {}
    if published:
        rows = await db.execute(
            select(
                DocumentVersion.id,
                Document.content_id,
                Document.kind,
                DocumentVersion.schema_version,
                DocumentVersion.payload["view"],
                DocumentVersion.payload["limitations"],
                DocumentVersion.payload["coverage"]["partial"],
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(set(published.values())))
        )
        views = {row[0]: (row[1], row[2], row[3], row[4], row[5], row[6]) for row in rows}
    results: dict[UUID, tuple[str | None, str | None, TaskResultDetail | None, str | None]] = {}
    tasks_by_id = {task.id: task for task in tasks}
    for task_id, version_id in published.items():
        task = tasks_by_id[task_id]
        row = views.get(version_id)
        if (
            row is None
            or task.content_id is None
            or row[0] != task.content_id
            or (row[1], row[2]) != ("report", _SUMMARY_SCHEMA)
        ):
            continue
        parsed = summary_from_view(row[3], task.content_id)
        if parsed is None:
            continue
        title, brief, sections = parsed
        preview = _preview(brief or title or (sections[0].text if sections else ""))
        results[task_id] = (
            preview,
            title,
            _summary_detail(version_id, parsed) if detail else None,
            partial_summary_scope(row[4], row[5]),
        )
    for task_id, parsed in parsed_outputs.items():
        task = tasks_by_id[task_id]
        spec = _mapping(task.input_manifest.get("semantic_inputs"))
        title, brief, sections = parsed
        preview = _preview(brief or title or (sections[0].text if sections else ""))
        if (
            spec.get("summary_stage") == "chapters"
            and title == "逐字稿摘录"
            and brief
            and brief.startswith("原文摘录：")
            and sections
            and (excerpt := brief.removeprefix("原文摘录：").strip())
            and sections[0].text.startswith(excerpt)
        ):
            preview = None
            parsed = (title, None, sections)
        results[task_id] = (
            preview,
            title,
            _summary_detail(None, parsed) if detail else None,
            None,
        )
    return results


async def read_registered_results(
    db: AsyncSession, tasks: list[Task], *, detail: bool
) -> dict[UUID, tuple[str | None, TaskResultDetail | None]]:
    """分段、时间轴和辅助任务只投影其冻结登记的可核验结构。"""
    version_ids: dict[UUID, UUID] = {}
    for task in tasks:
        if task.kind not in {"transcript.reading_layout", "live.topics"}:
            continue
        ids = task.result_manifest.get("result_version_ids")
        if not isinstance(ids, list) or len(ids) != 1:
            continue
        try:
            version_ids[task.id] = UUID(ids[0])
        except (TypeError, ValueError):
            continue
    versions: dict[UUID, tuple[UUID | None, str, str, object]] = {}
    if version_ids:
        rows = await db.execute(
            select(
                DocumentVersion.id,
                Document.content_id,
                Document.kind,
                DocumentVersion.schema_version,
                DocumentVersion.payload,
            )
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(set(version_ids.values())))
        )
        versions = {row[0]: (row[1], row[2], row[3], row[4]) for row in rows}
    timeline_ids = [
        version_ids[task.id]
        for task in tasks
        if task.kind == "live.topics" and task.id in version_ids
    ]
    timeline_entries: dict[UUID, list[tuple[str, str, int | None, int | None]]] = {}
    if timeline_ids:
        for version_id, heading, summary, start, end in await db.execute(
            select(
                TimelineEntry.timeline_version_id,
                TimelineEntry.heading,
                TimelineEntry.summary,
                TimelineEntry.start_ms,
                TimelineEntry.end_ms,
            )
            .where(TimelineEntry.timeline_version_id.in_(timeline_ids))
            .order_by(TimelineEntry.timeline_version_id, TimelineEntry.position)
        ):
            timeline_entries.setdefault(version_id, []).append((heading, summary, start, end))
    entity_ids: dict[UUID, list[UUID]] = {}
    for task in tasks:
        if task.kind != "live_segment.classify_entities":
            continue
        raw_ids = task.result_manifest.get("entity_ids")
        if not isinstance(raw_ids, list):
            continue
        parsed: list[UUID] = []
        for raw in raw_ids:
            try:
                parsed.append(UUID(raw))
            except (TypeError, ValueError):
                continue
        if parsed:
            entity_ids[task.id] = parsed
    entities: dict[UUID, tuple[str, str]] = {}
    all_entities = {entity_id for values in entity_ids.values() for entity_id in values}
    if all_entities:
        for entity_id, kind, name in await db.execute(
            select(FinancialEntity.id, FinancialEntity.kind, FinancialEntity.name).where(
                FinancialEntity.id.in_(all_entities)
            )
        ):
            entities[entity_id] = (kind, name)
    results: dict[UUID, tuple[str | None, TaskResultDetail | None]] = {}
    for task in tasks:
        if task.id in version_ids:
            row = versions.get(version_ids[task.id])
            if row is None or task.content_id is None or row[0] != task.content_id:
                continue
            version_id = version_ids[task.id]
            document_kind, schema, payload = row[1], row[2], row[3]
            if task.kind == "transcript.reading_layout" and schema == "transcript-reading.v1":
                annotations = _mapping(_mapping(payload).get("annotations"))
                sentences = paragraphs = 0
                for value in annotations.values():
                    row_annotations = _mapping(value)
                    sentence_ends = row_annotations.get("sentence_ends")
                    paragraph_ends = row_annotations.get("paragraph_ends")
                    if isinstance(sentence_ends, list):
                        sentences += len(sentence_ends)
                    if isinstance(paragraph_ends, list):
                        paragraphs += len(paragraph_ends)
                brief = f"形成 {sentences} 个句子断点、{paragraphs} 个段落断点"
                results[task.id] = (
                    brief,
                    TaskResultDetail(
                        version_id=version_id,
                        text=brief,
                        source_text=None,
                        edits=None,
                        title="语义分段结果",
                        brief=brief,
                    )
                    if detail
                    else None,
                )
            elif task.kind == "live.topics" and (
                schema.startswith("timeline-") or document_kind == "timeline"
            ):
                entries = timeline_entries.get(version_id, [])
                if not entries:
                    continue
                sections: list[TaskResultSection] = []
                for heading, summary, start, end in entries[:_MAX_SUMMARY_SECTIONS]:
                    if not heading.strip() or not summary.strip():
                        continue
                    title = heading
                    if start is not None:
                        end_label = _offset(end) if end is not None else "未定"
                        title = f"{_offset(start)}–{end_label} · {heading}"
                    sections.append(TaskResultSection(heading=title, text=summary))
                if not sections:
                    continue
                brief = f"本次登记版本包含 {len(entries)} 个主题节点"
                warning = task.result_manifest.get("timeline_warning")
                if (
                    isinstance(warning, str)
                    and warning
                    and any(entry[0] == LIVE_EXCERPT_HEADING for entry in entries)
                ):
                    # 登记成功只代表已发布该版本。旧版本中的摘录不能归到后续正常批次。
                    brief = f"本批主题分析未完成，已发布逐字稿摘录。{brief}"
                text = "\n\n".join(f"{item.heading}\n{item.text}" for item in sections)
                results[task.id] = (
                    brief,
                    TaskResultDetail(
                        version_id=version_id,
                        text=text,
                        source_text=None,
                        edits=None,
                        title="实时主题时间轴",
                        brief=brief,
                        sections=sections,
                    )
                    if detail
                    else None,
                )
        ids = entity_ids.get(task.id, [])
        if ids:
            sections = [
                TaskResultSection(heading=entities[item][1], text=entities[item][0])
                for item in ids
                if item in entities
            ]
            if sections:
                brief = f"{len(sections)} 个实体提及"
                results[task.id] = (
                    brief,
                    TaskResultDetail(
                        version_id=None,
                        text="\n".join(f"{item.heading} · {item.text} · 提及" for item in sections),
                        source_text=None,
                        edits=None,
                        title="财经实体识别",
                        brief=brief,
                        sections=sections,
                    )
                    if detail
                    else None,
                )
    return results


def task_charge_entries(ids: list[UUID] | Select[UUID]) -> Subquery:
    """每笔真实入账一行，未决请求保留空金额。汇总和明细共用过滤条件。"""
    from finintel.ai.service_policy import registered_provider_join

    state = UsageReservation.state
    currency = func.coalesce(UsageLedger.budget_currency, BudgetPeriod.currency)
    return (
        select(
            TaskAttempt.task_id,
            TaskAttempt.attempt_no,
            UsageReservation.id,
            UsageReservation.created_at,
            state,
            AgentRun.id.label("run_id"),
            ProviderConfig.provider,
            ProviderConfig.capability.label("service"),
            AgentRun.model_snapshot["model_id"].astext.label("model_id"),
            UsageReservation.tool_call_id,
            currency.label("currency"),
            UsageLedger.budget_amount.label("amount"),
            ledger_tokens().label("tokens"),
            ledger_audio_seconds().label("audio_seconds"),
            ledger_source().label("cost_source"),
        )
        .select_from(reservation_runs())
        .join(TaskAttempt, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(BudgetPeriod, BudgetPeriod.id == UsageReservation.day_budget_id)
        .join(ProviderConfig, registered_provider_join())
        .outerjoin(
            UsageLedger,
            (UsageLedger.reservation_id == UsageReservation.id)
            & UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
        )
        .where(
            TaskAttempt.task_id.in_(ids),
            ProviderConfig.provider != "fake",
            AgentRun.model_snapshot["simulated"].as_boolean().is_not(True),
            or_(UsageLedger.id.is_not(None), state.in_(("submitted", "unknown"))),
        )
        .subquery()
    )


async def read_task_bills(db: AsyncSession, tasks: list[Task]) -> dict[UUID, list[TaskBill]]:
    if not tasks:
        return {}
    charges = task_charge_entries([task.id for task in tasks]).c
    rows = await db.execute(
        select(
            charges.task_id,
            charges.currency,
            func.sum(charges.amount).label("amount"),
            func.sum(charges.tokens).label("tokens"),
            func.sum(charges.audio_seconds).label("audio_seconds"),
            *cost_columns(charges.amount, charges.cost_source),
            func.bool_or(charges.state == "submitted").label("pending"),
            func.bool_or(charges.state == "unknown").label("unknown"),
        )
        .group_by(charges.task_id, charges.currency)
        .order_by(charges.currency)
    )
    bills: dict[UUID, list[TaskBill]] = {}
    for row in rows:
        bills.setdefault(row.task_id, []).append(
            TaskBill(
                currency=row.currency,
                tokens=row.tokens,
                audio_seconds=row.audio_seconds,
                amount=format(row.amount, "f") if row.amount is not None else None,
                cost_sources=cost_sources(row._mapping),
                estimated=row.cost_manual_upper_bound is not None or row.cost_estimated is not None,
                pending=row.pending,
                unknown=row.unknown,
            )
        )
    return bills


async def read_task_contexts(
    db: AsyncSession,
    tasks: list[Task],
    *,
    detail: bool = False,
    delivered: set[UUID] | None = None,
    recovered: set[UUID] | None = None,
) -> dict[UUID, TaskContext]:
    content_ids = {task.content_id for task in tasks if task.content_id is not None}
    subjects = {}
    if content_ids:
        rows = await db.execute(context_query().where(Content.id.in_(content_ids)))
        subjects = {row[0]: row for row in rows}
    segment_ids = {task.id: _segment_id(task) for task in tasks}
    ids = {value for value in segment_ids.values() if value is not None}
    segments = {}
    if ids:
        segments = {
            row.id: row
            for row in await db.scalars(
                select(TranscriptSegment).where(TranscriptSegment.id.in_(ids))
            )
        }
    # 历史任务仍能辨认来源，但已隐藏场次不提供导航入口。
    session_ids = {row[3] for row in subjects.values() if row[3] is not None}
    visible_sessions = set()
    if session_ids:
        visible_sessions = set(
            await db.scalars(
                select(LiveSession.id).where(
                    LiveSession.id.in_(session_ids), visible("live", LiveSession.id)
                )
            )
        )
    bills = await read_task_bills(db, tasks)
    text_results = await read_text_results(db, tasks, detail=detail)
    summary_results = await read_summary_results(db, tasks, detail=detail)
    registered_results = await read_registered_results(db, tasks, detail=detail)
    auxiliary_results = await read_auxiliary_results(db, tasks, detail=detail)
    result = {}
    for task in tasks:
        subject = subjects.get(task.content_id) if task.content_id is not None else None
        segment_id = segment_ids[task.id]
        segment = segments.get(segment_id) if segment_id is not None else None
        confirmed = delivered is not None and task.id in delivered
        scope = task_scope(task, segment, delivered=confirmed)
        if recovered and task.id in recovered:
            scope = f"{scope} · 历史失败，已恢复" if scope else "历史失败，已恢复"
        session_id = subject[3] if subject and subject[3] in visible_sessions else None
        summary = result_summary(task, delivered=confirmed)
        review = task_review_detail(task, detail=detail)
        preview, result_detail, source = text_results.get(task.id, (None, None, None))
        if task.kind == "live_segment.correct" and source is None:
            source = "simulated" if task.result_manifest.get("simulated") is True else "unknown"
        if source == "legacy":
            summary = "历史任务本地保留原稿，未调用校对模型"
        if task.id in summary_results:
            preview, summary_title, result_detail, partial_scope = summary_results[task.id]
            if partial_scope:
                scope = f"{scope} · {partial_scope}" if scope else partial_scope
            if summary_title:
                summary = summary_title
        if task.id in registered_results:
            preview, result_detail = registered_results[task.id]
        if task.id in auxiliary_results:
            preview, result_detail, auxiliary_scope = auxiliary_results[task.id]
            if preview is not None:
                summary = preview
            if auxiliary_scope is not None:
                scope = auxiliary_scope
        simulated = task.result_manifest.get("simulated")
        if (
            subject is not None
            or scope is not None
            or summary is not None
            or preview is not None
            or result_detail is not None
            or review is not None
            or task.id in bills
            or isinstance(simulated, bool)
        ):
            result[task.id] = TaskContext(
                bills=bills.get(task.id, []),
                content_title=subject[1] if subject else None,
                creator_name=subject[2] if subject else None,
                live_session_id=session_id,
                playback_start_ms=playback_start_ms(task, segment)
                if detail and session_id
                else None,
                sequence=task_sequence(task, segment) if session_id else None,
                platform=cast(
                    Literal["bilibili", "douyin"] | None,
                    subject[4] if subject and subject[4] in ("bilibili", "douyin") else None,
                ),
                scope=scope,
                result_summary=summary,
                correction_source=source,
                result_preview=preview,
                result_detail=result_detail,
                review_detail=review,
                simulated=simulated if isinstance(simulated, bool) else None,
            )
    return result
