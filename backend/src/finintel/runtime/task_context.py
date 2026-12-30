"""任务中心只读展示；只提取明确允许展示的业务字段。"""

import re
from typing import Literal, NamedTuple, cast
from uuid import UUID

from sqlalchemy import ColumnElement, Select, Text, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Subquery

from finintel.call_diagnostics import failure_label
from finintel.chapter_evidence import chapter_hashes, chapter_origin_matches, page_source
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
    TaskResultDetail,
    TaskResultSection,
    TaskReviewDetail,
)
from finintel.runtime.task_correction import read_correction_result
from finintel.runtime.task_issues import read_issue_histories
from finintel.runtime.task_reconciliation import classifications
from finintel.runtime.task_replacements import read_replacements
from finintel.search import contains, label_selected
from finintel.summary_phases import (
    EDITIONS,
    LIVE_EXCERPT_HEADING,
    LOCAL_ASSEMBLY_NOTE,
    LOCAL_CHAPTER_NOTE,
    PROFILE_PHASES,
    SYNTHESIS_POLICY,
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
    # 搜索与其他字段按 OR 组合。让每个词独立匹配内容集合，避免逐任务查询来源。
    matches = context_query().with_only_columns(Content.id).where(or_(*options)).correlate(None)
    # 与原 EXISTS 一致，无内容的任务在此分支明确为 False（包括取反时）。
    return Task.content_id.is_not(None) & Task.content_id.in_(matches)


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _offset(ms: int) -> str:
    hours, remainder = divmod(ms // 1000, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = f".{ms % 1000:03d}" if ms % 1000 else ""
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{fraction}"


def task_segment_id(task: Task) -> UUID | None:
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
    hashes = chapter_hashes(result.get("chapter_plan"), digest)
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
        source = page_source(_mapping(value), digest, hashes[index] if hashes else None)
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
    if count == total and (
        (task.state != "SUCCESS" and not delivered)
        or not chapter_origin_matches(task)
        or page_keys != count
        or set(pages) != set(range(count))
        or workflow.get("inflight") != []
        or result.get("next_request")
        or not result.get("chapters")
    ):
        total = None
    number = f"{count}/{total}" if total else str(count)
    labels = [f"分章整理 · 已处理 {number} 页"]
    if total and len(set(pages.values())) > 1:
        labels.append(
            "、".join(
                f"{source or '模型'} {sum(v == source for v in pages.values())}/{total} 页"
                for source in ("", "本地摘录", "本地补引")
                if source in pages.values()
            )
        )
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
    if (
        task.kind in ("live.summary", "live.analysis")
        and data.get("code") == "PT-010"
        and data.get("timeline_rebuild")
    ):
        return "下播后重建时间轴"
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
                    source = page_source(_mapping(steps.get(key)), data.get("digest"))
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
        if (
            recovery
            and data.get("synthesis_policy") == SYNTHESIS_POLICY
            and data.get("continue_detail") is True
            and not task.result_manifest.get("result_version_ids")
        ):
            return "详述 · 记录未通过的分组"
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
        and (
            reason.startswith("uncited_chapter_anchors@sections:")
            or reason == "SUMMARY_CITATIONS_MISSING"
        )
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
}
_REPORT_SCHEMAS = {
    "live.summary": "transcript_final_v1",
    "live.partial_report": "live-partial-offline-v1",
}
_PREVIEW_LENGTH = 160
_MAX_SUMMARY_SECTIONS = 80


def _single_result_id(task: Task) -> UUID | None:
    ids = task.result_manifest.get("result_version_ids")
    if not isinstance(ids, list) or len(ids) != 1:
        return None
    try:
        return UUID(ids[0]) if isinstance(ids[0], str) else None
    except ValueError:
        return None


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


class _ReportResult(NamedTuple):
    version_id: UUID
    data: dict[str, object]
    body: str
    coverage: object
    limitations: object


async def _owned_reports(
    db: AsyncSession, tasks: list[Task], kind: str, *, detail: bool
) -> dict[UUID, _ReportResult]:
    """按冻结版本批量核对归属。允许历史版本，不用当前报告替代任务产物。"""
    owners = {
        task.id: (task, version)
        for task in tasks
        if task.kind == kind
        and task.content_id is not None
        and (version := _single_result_id(task)) is not None
    }
    if not owners:
        return {}
    summary = kind == "live.summary"
    payload = DocumentVersion.payload
    coverage = payload["coverage"]
    view = payload["view"]
    query = (
        select(
            DocumentVersion.id,
            Document.content_id,
            LiveSession.id,
            DocumentVersion.input_hash,
            payload["task_id"].astext,
            view if summary else payload["report"],
            DocumentVersion.body if detail and not summary else literal(""),
            coverage["partial"] if summary else coverage,
            payload["limitations"],
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(LiveSession, LiveSession.content_id == Document.content_id)
        .where(
            DocumentVersion.id.in_({version for _, version in owners.values()}),
            Document.kind == "report",
            DocumentVersion.schema_version == _REPORT_SCHEMAS[kind],
            coverage["session_id"].astext == LiveSession.id.cast(Text),
            coverage["content_id"].astext == Document.content_id.cast(Text),
        )
    )
    if summary:
        query = query.where(
            view["session_id"].astext == LiveSession.id.cast(Text),
            view["content_id"].astext == Document.content_id.cast(Text),
            or_(
                view["task_id"].astext.is_(None),
                view["task_id"].astext == payload["task_id"].astext,
            ),
        )
    rows = {row[0]: row for row in await db.execute(query)}
    results = {}
    for task_id, (task, version) in owners.items():
        row = rows.get(version)
        if row is None:
            continue
        _, content, session, digest, publisher, data, body, scope, limits = row
        spec = _mapping(task.input_manifest.get("semantic_inputs"))
        if (
            content == task.content_id
            and spec.get("session_id") == str(session)
            and spec.get("content_id", str(content)) == str(content)
            and publisher == str(task_id)
            and digest
            and spec.get("digest") == digest
        ):
            results[task_id] = _ReportResult(version, _mapping(data), body, scope, limits)
    return results


async def read_auxiliary_results(
    db: AsyncSession, tasks: list[Task], *, detail: bool
) -> dict[UUID, tuple[str | None, TaskResultDetail | None, str | None]]:
    """阶段报告和报告索引只展示冻结产物、覆盖与来源计数，不提供正式结果定位。"""

    reports = await _owned_reports(db, tasks, "live.partial_report", detail=detail)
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
        if task.id in reports:
            owned = reports[task.id]
            report = owned.data
            title = _plain(report.get("title")) or "阶段报告"
            preview = _plain(report.get("brief")) or title
            coverage = _coverage_summary(owned.coverage)
            results[task.id] = (
                preview,
                TaskResultDetail(
                    version_id=owned.version_id,
                    text=owned.body,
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
    db: AsyncSession, tasks: list[Task], segments: dict[UUID, TranscriptSegment], *, detail: bool
) -> dict[UUID, tuple[str | None, TaskResultDetail | None, CorrectionSource | None]]:
    result_ids = {task.id: _single_result_id(task) for task in tasks if task.kind in _TEXT_RESULTS}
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
            Document.id,
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.id.in_(ids))
    )
    versions = {row[0]: row for row in rows}
    results = {}
    for task in tasks:
        key = result_ids.get(task.id)
        row = versions.get(key) if key is not None else None
        if row is None or row[1] != task.content_id or task.content_id is None:
            continue
        if (row[2], row[3]) != _TEXT_RESULTS.get(task.kind):
            continue
        text = row[4]
        output = None
        if task.kind == "live_segment.correct":
            inputs = _mapping(task.input_manifest.get("semantic_inputs"))
            spec = _mapping(inputs.get("correction")) or inputs
            segment_id = task_segment_id(task)
            segment = segments.get(segment_id) if segment_id is not None else None
            if "segment_id" in spec and (
                segment is None
                or segment.content_id != task.content_id
                or segment.corrected_document_id != row[6]
            ):
                continue
            if detail:
                output = await read_correction_result(db, task, row[0], text, spec, segment)
        elif detail:
            output = TaskResultDetail(version_id=row[0], text=text, source_text=None, edits=None)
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
    published = await _owned_reports(db, tasks, "live.summary", detail=detail)
    parsed_outputs: dict[UUID, tuple[str | None, str | None, list[TaskResultSection]]] = {}
    for task in tasks:
        if task.kind != "live.summary" or task.content_id is None:
            continue
        # 版本登记不完整或归属不符时，不能退回未核对的阶段输出。
        if task.result_manifest.get("result_version_ids") not in (None, []):
            continue
        if task.state not in ("SUCCESS", "PARTIAL_SUCCESS"):
            continue
        parsed = summary_from_output(task.result_manifest.get("output"))
        if parsed is not None:
            parsed_outputs[task.id] = parsed
    results: dict[UUID, tuple[str | None, str | None, TaskResultDetail | None, str | None]] = {}
    tasks_by_id = {task.id: task for task in tasks}
    for task_id, owned in published.items():
        task = tasks_by_id[task_id]
        assert task.content_id is not None
        parsed = summary_from_view(owned.data, task.content_id)
        if parsed is None:
            continue
        title, brief, sections = parsed
        preview = _preview(brief or title or (sections[0].text if sections else ""))
        notes = [partial_summary_scope(owned.limitations, owned.coverage)]
        blocks = owned.data.get("sections")
        if isinstance(blocks, list) and blocks and all(isinstance(row, dict) for row in blocks):
            from finintel.timeline.summary_view import _UNMATCHED

            withheld = sum(
                row.get("text") == _UNMATCHED or row.get("heading") == "待核对主题"
                for row in blocks
            )
            if withheld:
                notes.append(f"{withheld}/{len(blocks)} 节仅有核对提示或待核对标题")
        results[task_id] = (
            preview,
            title,
            _summary_detail(owned.version_id, parsed) if detail else None,
            " · ".join(note for note in notes if note) or None,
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
    recovery_targets: dict[UUID, UUID] | None = None,
    repeated: set[UUID] | None = None,
) -> dict[UUID, TaskContext]:
    content_ids = {task.content_id for task in tasks if task.content_id is not None}
    subjects = {}
    if content_ids:
        rows = await db.execute(context_query().where(Content.id.in_(content_ids)))
        subjects = {row[0]: row for row in rows}
    segment_ids = {task.id: task_segment_id(task) for task in tasks}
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
    successors = await read_replacements(db, tasks)
    histories = await read_issue_histories(
        db,
        {t.id for t in tasks if detail or (repeated and t.id in repeated)},
        {t.id for t in tasks if t.state == "SUCCESS"} | (delivered or set()),
        detail=detail,
    )
    terminal_ids = [
        t.id for t in tasks if t.state in ("SUCCESS", "FAILED", "PARTIAL_SUCCESS", "RETRY_WAITING")
    ]
    cases = (
        (
            await db.execute(
                select(classifications).where(classifications.c.task_id.in_(terminal_ids))
            )
        ).all()
        if terminal_ids
        else []
    )
    kinds = {row.task_id: row.kind for row in cases}
    tags = {row.task_id: row.tag for row in cases}
    uncertain = set(kinds)
    from finintel.runtime.exception_review import read_reviews

    reviews = await read_reviews(db, tasks, uncertain, recovered or set())
    bills = await read_task_bills(db, tasks)
    text_results = await read_text_results(db, tasks, segments, detail=detail)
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
        review_state = reviews.get(task.id)
        if (
            task.state == "FAILED"
            and not (recovered and task.id in recovered)
            and not (review_state and review_state.archived)
            and (note := failure_label(task.result_manifest.get("failure")))
        ):
            scope = f"{scope} · {note}" if scope else note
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
            task.id in reviews
            or task.id in uncertain
            or task.id in successors
            or task.id in histories
            or subject is not None
            or scope is not None
            or summary is not None
            or preview is not None
            or result_detail is not None
            or review is not None
            or task.id in bills
            or isinstance(simulated, bool)
        ):
            result[task.id] = TaskContext(
                reconciliation_kind=kinds.get(task.id),
                closure_tag=tags.get(task.id),
                exception_status="REVIEW_REQUIRED"
                if review_state and task.id in uncertain and kinds[task.id] != "DELIVERED"
                else review_state.status
                if review_state
                else None,
                archived=review_state.archived if review_state else False,
                review_tag=review_state.tag if review_state else None,
                issue_history=histories.get(task.id),
                recovery_task_id=recovery_targets.get(task.id)
                if (
                    detail
                    and session_id
                    and recovery_targets
                    and recovered
                    and task.id in recovered
                    and task.id not in uncertain
                )
                else None,
                replacement_task_id=successors.get(task.id),
                historical_state="RECONCILING"
                if task.id in uncertain
                else "RECOVERED"
                if recovered and task.id in recovered
                else None,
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
