"""任务中心、直播进度共用的只读交付投影。不得用于调度、重算或费用授权。"""

import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID as PyUUID

from sqlalchemy import (
    BindParameter,
    ColumnElement,
    Integer,
    Numeric,
    Text,
    and_,
    any_,
    case,
    cast,
    column,
    false,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH, UUID, array
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.selectable import CTE

from finintel.db.models import (
    AgentRun,
    AuditLog,
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    Report,
    SourceAnchor,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
    VersionCitation,
    VersionInput,
)
from finintel.history import visible
from finintel.runtime.exception_receipts import evidence, receipts
from finintel.runtime.exception_receipts import receipt_uuid as _uuid
from finintel.runtime.ledger_usage import reservation_runs
from finintel.task_stages import task_stage_expr

_SCHEMA = "transcript_final_v1"

# 仅限固定的内部状态。历史记录、失败和未决预留都远少于成功记录。
# 通用计划必须看到常量才能使用真实分布估算行数，业务筛选值仍走参数绑定。
_PARTIAL = literal("PARTIAL_SUCCESS", literal_execute=True)
_FAILED = literal("FAILED", literal_execute=True)
_UNSETTLED = tuple(
    literal(state, literal_execute=True) for state in ("reserved", "submitted", "unknown")
)


def _json(value: object) -> ColumnElement[Any]:
    return cast(literal(json.dumps(value, ensure_ascii=False)), JSONB)


_pending = (
    select(TaskAttempt.task_id)
    .select_from(reservation_runs())
    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
    .where(UsageReservation.state.in_(_UNSETTLED))
    .cte()
)


def _clear(task: Any) -> ColumnElement[bool]:
    result = task.result_manifest
    return and_(
        task.id.not_in(select(_pending.c.task_id)),
        task.control_reason.is_distinct_from("unknown_external_side_effect"),
        result["manual_reconciliation_required"].astext.is_distinct_from("true"),
        *(
            func.coalesce(item["side_effect_state"].astext, "").not_in(("submitted", "unknown"))
            for item in (result, result["failure"], result["recovery"])
        ),
    )


def _chapter_pages() -> CTE:
    """先按历史分章任务核验分页，不为每份可能匹配的报告重新展开全部检查点。"""
    task = aliased(Task, name="chapter_owner")
    result = task.result_manifest
    spec = task.input_manifest["semantic_inputs"]
    workflow = result["workflows"]["summary-v1"]
    steps = workflow["steps"]
    entries = func.jsonb_each(
        case((func.jsonb_typeof(steps) == "object", steps), else_=func.jsonb_build_object())
    ).table_valued(column("key", Text), column("value", JSONB))
    key, step = entries.c.key, entries.c.value
    page = key.regexp_match("^chapter_page:(0|[1-9][0-9]{0,6})$")
    index = case((page, cast(func.split_part(key, ":", 2), Numeric)))
    sections = step["output"]["sections"]
    valid = and_(
        or_(page, key.regexp_match("^chapter_merge:[0-9]+:[0-9]+$")),
        step["digest"].astext == spec["digest"].astext,
        or_(step.contains(_json({"local": True})), _uuid(step["run_id"].astext).is_not(None)),
        func.jsonb_typeof(sections) == "array",
        sections[0].is_not(None),
        ~sections.path_exists(
            cast(
                literal(
                    '$[*] ? (!exists(@.anchor_refs[0]) || @.anchor_refs.type() != "array" '
                    '|| !exists(@.text) || @.text.type() != "string" || @.text == "")'
                ),
                JSONPATH,
            )
        ),
    )
    # 同页不同小节可共享原文。只展开锚点数组，逐页去重一次，同时用于合集和总数。
    anchors = func.jsonb_array_elements(
        func.jsonb_path_query_array(
            case((page, sections), else_=_json([])), cast(literal("$[*].anchor_refs[*]"), JSONPATH)
        )
    ).table_valued(column("value", JSONB))
    unique = (
        select(func.coalesce(func.jsonb_agg(anchors.c.value.distinct()), _json([])).label("refs"))
        .select_from(anchors)
        .correlate(entries)
        .lateral()
    )
    return (
        select(
            task.id.label("task_id"),
            func.sum(func.jsonb_array_length(unique.c.refs)).label("total"),
            func.jsonb_path_query_array(
                func.jsonb_agg(unique.c.refs),
                cast(literal("$[*][*]"), JSONPATH),
                type_=JSONB,
            ).label("refs"),
        )
        .select_from(task)
        .join(entries, true())
        .join(unique, true())
        .where(
            task.state == _PARTIAL,
            task.kind.in_(("live.summary", "live.analysis")),
            spec["code"].astext == "PT-010",
            spec["summary_stage"].astext == "chapters",
            task.input_manifest.contains(_json({"external_side_effects": False})),
            result["source_task_id"].astext == spec["recovered_from_task_id"].astext,
            _uuid(spec["recovered_from_task_id"].astext).is_not(None),
            result["next_request"].astext.is_(None),
            result["chapters"][0]["sections"][0].is_not(None),
            workflow["inflight"] == _json([]),
        )
        .group_by(task.id)
        .having(func.bool_and(valid.is_(True)), func.max(index) + 1 == func.count(index))
        .cte()
        .prefix_with("MATERIALIZED")
    )


_pages = _chapter_pages()


def _matching_pages(task: Any, lines: Any) -> ColumnElement[bool]:
    # 互包含核对合集，逐页去重后的总数还须等于冻结行数，防止跨页重复。
    expected = func.jsonb_path_query_array(
        lines,
        cast(literal("$[*].anchor_id"), JSONPATH),
        type_=JSONB,
    )
    return (
        select(_pages.c.task_id)
        .where(
            _pages.c.task_id == task.id,
            lines[0]["anchor_id"].astext.is_not(None),
            _pages.c.total == func.jsonb_array_length(expected),
            _pages.c.refs.contains(expected),
            _pages.c.refs.contained_by(expected),
        )
        .correlate_except(_pages)
        .exists()
    )


def _unique_lines(lines: Any) -> ColumnElement[bool]:
    # JSONB 包含判断忽略重复项，且会接受只剩部分字段的引用。坏快照不能令整页查询报错。
    items = func.jsonb_array_elements(
        case((func.jsonb_typeof(lines) == "array", lines), else_=_json([]))
    ).table_valued(column("value", JSONB))
    line = items.c.value
    fields = array(
        [
            "anchor_id",
            "raw_version_id",
            "corrected_version_id",
            "start_ms",
            "end_ms",
            "precision",
            "raw_text",
            "text",
        ]
    )
    return (
        select(
            (func.count(func.distinct(_uuid(line["anchor_id"].astext))) == func.count())
            & func.bool_and(line.has_all(fields))
        )
        .select_from(items)
        .correlate_except(items)
        .scalar_subquery()
    )


def _coverage_matches(coverage: Any, view: Any) -> ColumnElement[bool]:
    """与 published_summary 一样按冻结时长重算整数基点。开放尾缺口可无分母。"""

    def integer(field: Any) -> Any:
        return case((field.astext.regexp_match("^[0-9]{1,18}$"), cast(field.astext, Numeric)))

    duration = integer(coverage["duration_ms"])
    transcribed = integer(coverage["transcribed_ms"])
    rate = coverage["transcribed_bps"]
    gaps = coverage["gaps"]
    return and_(
        rate == view["transcribed_bps"],
        transcribed.is_not(None),
        or_(
            and_(coverage["duration_ms"] == _json(None), rate == _json(None)),
            and_(
                duration > 0,
                transcribed <= duration,
                func.jsonb_typeof(rate) == "number",
                rate.astext == view["transcribed_bps"].astext,
                integer(rate) == func.div(transcribed * 10000, func.nullif(duration, 0)),
            ),
        ),
        gaps == view["gaps"],
        func.jsonb_typeof(gaps) == "array",
        ~gaps.path_exists(
            cast(
                literal(
                    '$[*] ? (!exists(@.start_ms) || @.start_ms.type() != "number" '
                    '|| @.start_ms < 0 || !exists(@.end_ms) || (@.end_ms.type() != "null" && '
                    '(@.end_ms.type() != "number" || @.end_ms <= @.start_ms)))'
                ),
                JSONPATH,
            )
        ),
    )


def _readable(view: Any) -> ColumnElement[bool]:
    """阅读正文必须来自正式投影。封面、摘要和引用记录不能单独证明交付。"""
    sections = view["sections"]
    citations = func.jsonb_path_query_array(
        view, cast(literal("$.citations[*].anchor_id"), JSONPATH), type_=JSONB
    )
    section_refs = func.jsonb_path_query_array(
        sections, cast(literal("$[*].anchor_ids[*]"), JSONPATH), type_=JSONB
    )
    invalid = cast(
        literal(
            '$[*] ? (!exists(@.heading) || @.heading.type() != "string" '
            '|| @.heading like_regex "^[[:space:]]*$" || !exists(@.text) '
            '|| @.text.type() != "string" || @.text like_regex "^[[:space:]]*$" '
            '|| !exists(@.anchor_ids[0]) || @.anchor_ids.type() != "array")'
        ),
        JSONPATH,
    )
    return and_(
        view.contains(_json({"simulated": False})),
        *(
            and_(func.jsonb_typeof(field) == "string", field.astext.regexp_match("[^[:space:]]"))
            for field in (
                view["version"],
                view["title"],
                view["brief"]["heading"],
                view["brief"]["text"],
            )
        ),
        view["brief"]["anchor_ids"][0].astext.is_not(None),
        func.jsonb_typeof(sections) == "array",
        sections[0]["text"].astext.is_not(None),
        ~sections.path_exists(invalid),
        sections.path_exists(
            cast(
                literal(
                    '$[*] ? (!(@.text like_regex "^[[:space:]]*'
                    '此段含未匹配的数字，请查看下方引用。[[:space:]]*$"))'
                ),
                JSONPATH,
            )
        ),
        ~view["citations"].path_exists(
            cast(
                literal(
                    "$[*] ? (!exists(@.raw_text) || !exists(@.text) "
                    '|| @.start_ms.type() != "number" || @.end_ms.type() != "number" '
                    "|| @.start_ms < 0 || @.end_ms <= @.start_ms "
                    '|| @.raw_text.type() != "string" || @.text.type() != "string" '
                    '|| @.raw_text like_regex "^[[:space:]]*$" '
                    '|| @.text like_regex "^[[:space:]]*$")'
                ),
                JSONPATH,
            )
        ),
        citations.contains(view["brief"]["anchor_ids"]),
        citations.contains(section_refs),
        _unique_lines(view["citations"]),
    )


def _safe_array(value: Any) -> Any:
    return case((func.jsonb_typeof(value) == "array", value), else_=func.jsonb_build_array())


def _covers_citations(lines: Any, citations: Any) -> ColumnElement[bool]:
    """两侧已分别要求锚点唯一。按锚点匹配后再逐项包含核验，避免整数组两两比较。"""
    frozen = func.jsonb_array_elements(_safe_array(lines)).table_valued(column("value", JSONB))
    cited = func.jsonb_array_elements(_safe_array(citations)).table_valued(column("value", JSONB))
    matched = (
        select(func.count())
        .select_from(frozen)
        .join(cited, frozen.c.value["anchor_id"].astext == cited.c.value["anchor_id"].astext)
        .where(frozen.c.value.contains(cited.c.value))
        .correlate_except(frozen, cited)
        .scalar_subquery()
    )
    return matched == func.jsonb_array_length(_safe_array(citations))


def _summary(task: Any, *, chapters: bool) -> ColumnElement[bool]:
    spec = task.input_manifest["semantic_inputs"]
    version = DocumentVersion
    payload = version.payload
    # 大场次的报告存储在 TOAST 中。按候选版本投影一次，避免 PostgreSQL
    # 内联后为每个字段重复解压整份报告。只在本次查询中共享，仍逐项核验证据。
    snapshot = (
        select(payload["view"].label("view"), payload["coverage"].label("coverage"))
        .correlate(version)
        .offset(0)
        .lateral()
    )
    view = snapshot.c.view
    coverage = snapshot.c.coverage
    session = spec["session_id"].astext
    query = (
        select(version.id)
        .join_from(version, snapshot, true())
        .join(Document, Document.id == version.document_id)
        .join(Report, Report.document_id == Document.id)
        .join(Content, Content.id == Document.content_id)
        .join(LiveSession, LiveSession.content_id == Content.id)
        .where(
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            LiveSession.id == _uuid(session),
            Document.content_id == task.content_id,
            Document.kind == "report",
            Document.state == "active",
            Document.current_version_id.is_not(None),
            Report.content_id == task.content_id,
            Report.kind == "live_transcript",
            Report.report_key == _SCHEMA + ":" + session,
            version.origin == "ai",
            version.schema_version == _SCHEMA,
            version.input_hash == spec["digest"].astext,
            coverage["session_id"].astext == session,
            coverage["content_id"].astext == cast(task.content_id, Text),
            _coverage_matches(coverage, view),
            _unique_lines(coverage["lines"]),
            payload.contains(_json({"simulated": False})),
            view["content_id"].astext == cast(task.content_id, Text),
            view["session_id"].astext == session,
            _covers_citations(coverage["lines"], view["citations"]),
            _readable(view),
        )
        .correlate(task)
    )
    if chapters:
        publisher = aliased(Task, name="summary_publisher")
        query = query.join(publisher, publisher.id == _uuid(payload["task_id"].astext)).where(
            publisher.kind == "live.summary",
            publisher.content_id == task.content_id,
            publisher.input_manifest["semantic_inputs"]["digest"].astext == spec["digest"].astext,
            publisher.input_manifest["semantic_inputs"]["session_id"].astext == session,
            publisher.state.in_(("SUCCESS", "PARTIAL_SUCCESS")),
            _clear(publisher),
            publisher.input_manifest["semantic_inputs"]["base"].astext.is_not_distinct_from(
                spec["base"].astext
            ),
            publisher.result_manifest["result_version_ids"]
            == func.jsonb_build_array(cast(version.id, Text)),
            _matching_pages(task, coverage["lines"]),
        )
    else:
        ids = task.result_manifest["result_version_ids"]
        query = query.where(
            version.id == _uuid(ids[0].astext),
            ids[1].is_(None),
            payload["task_id"].astext == cast(task.id, Text),
        )
    return query.exists()


def _amount(value: Any) -> Any:
    return case(
        (
            value.regexp_match("^[0-9]{1,18}([.][0-9]{1,18})?([Ee]-?[0-9]{1,2})?$"),
            cast(value, Numeric),
        )
    )


def _empty_asr(task: Any) -> ColumnElement[bool]:
    """与 coverage._verified_no_speech 的双请求分支对齐，并核对版本、运行和账本归属。"""
    result = task.result_manifest
    p = DocumentVersion.payload
    first, second = p["attempts"][0], p["attempts"][1]
    request = "provider_request_id"
    return (
        select(DocumentVersion.id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(AgentRun, AgentRun.id == DocumentVersion.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(
            DocumentVersion.id == _uuid(result["raw_version_id"].astext),
            result["result_version_ids"] == func.jsonb_build_array(cast(DocumentVersion.id, Text)),
            Document.kind == "raw_asr",
            Document.content_id == task.content_id,
            DocumentVersion.schema_version == "raw_asr.v1",
            func.btrim(DocumentVersion.body) == "",
            TaskAttempt.task_id == task.id,
            AgentRun.state == "VALIDATED",
            AgentRun.agent_kind == "asr",
            UsageLedger.id == _uuid(result["ledger_id"].astext),
            UsageReservation.state == "settled",
            UsageLedger.provider_request_id == p[request].astext,
            UsageLedger.native_amount == _amount(p["actual_cost"].astext),
            UsageLedger.native_currency == p["cost_currency"].astext,
            UsageLedger.usage.contains(_json({"simulated": False, "real_supplier_spend": True})),
            UsageLedger.usage.contains(p["usage"]),
            p.contains(_json({"simulated": False, "text": "", "usage": {"requests": 2}})),
            p["attempts"][2].is_(None),
            func.btrim(p[request].astext) != "",
            func.btrim(first[request].astext) != "",
            func.btrim(first[request].astext) != func.btrim(p[request].astext),
            second[request].astext == p[request].astext,
            first.contains(_json({"role": "initial", "preprocessing": "pcm16-v1"})),
            second.contains(_json({"role": "empty_recovery", "preprocessing": "gain-v1"})),
            func.btrim(p["cost_currency"].astext) != "",
            *(
                and_(
                    attempt.contains(_json({"outcome": "empty", "usage": {"requests": 1}})),
                    attempt["cost_currency"].astext == p["cost_currency"].astext,
                    _amount(attempt["duration_seconds"].astext)
                    == _amount(p["duration_seconds"].astext),
                )
                for attempt in (first, second)
            ),
            *(
                _amount(first[path].astext) + _amount(second[path].astext)
                == _amount(p[path].astext)
                for path in (("usage", "audio_seconds"), ("actual_cost",))
            ),
        )
        .correlate(task)
        .exists()
    )


def _refusal_tasks() -> CTE:
    # 预留与账本没有按运行、预留反查的索引。仅收集旧评测中待核的拒答，
    # 两张表各自按这批 ID 过滤一次，不为每条历史任务重新关联全部已结算调用。
    owner = aliased(Task, name="review_owner")
    review = owner.result_manifest["prompt_review"]
    candidate = review["candidate"]
    runs = (
        select(owner.id.label("task_id"), AgentRun.id.label("run_id"))
        .join(AgentRun, AgentRun.id == _uuid(candidate["agent_run_id"].astext))
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            owner.state == _PARTIAL,
            or_(owner.kind == "prompt.test", owner.kind.like("prompt.test.%")),
            review["mode"].astext == "provider",
            candidate.contains(_json({"valid": False, "output": None})),
            TaskAttempt.task_id == owner.id,
            AgentRun.agent_kind == review["task_code"].astext,
            AgentRun.state == literal("PARTIAL", literal_execute=True),
        )
        .cte()
    )

    def ids(field: Any) -> Any:
        return any_(cast(select(func.array_agg(field)).scalar_subquery(), ARRAY(UUID)))

    settled = (
        select(runs.c.task_id, UsageReservation.id.label("reservation_id"))
        .join(UsageReservation, UsageReservation.agent_run_id == runs.c.run_id)
        .where(
            UsageReservation.state == "settled", UsageReservation.agent_run_id == ids(runs.c.run_id)
        )
        .cte()
    )
    return (
        select(settled.c.task_id)
        .join(UsageLedger, UsageLedger.reservation_id == settled.c.reservation_id)
        .where(
            UsageLedger.reservation_id == ids(settled.c.reservation_id),
            UsageLedger.usage.contains(_json({"simulated": False, "real_supplier_spend": True})),
        )
        .cte()
    )


_refusals = _refusal_tasks()


def _review(task: Any) -> ColumnElement[bool]:
    report = task.result_manifest["prompt_review"]
    baseline, candidate = report["baseline"], report["candidate"]
    # 旧版基线无输出时也会给候选写入“未调用”原因。只有实际运行的明确拒答可无正文。
    return and_(
        report["mode"].astext.in_(("provider", "replay")),
        func.btrim(report["task_code"].astext) != "",
        func.jsonb_typeof(report["sample_version_ids"]) == "array",
        func.jsonb_typeof(report["safe_to_review"]) == "boolean",
        or_(
            report["mode"].astext == "replay",
            and_(
                _uuid(baseline["agent_run_id"].astext) != _uuid(candidate["agent_run_id"].astext),
                _amount(baseline["cost_cny"].astext).is_not(None),
                _amount(candidate["cost_cny"].astext).is_not(None),
            ),
        ),
        *(
            and_(
                func.jsonb_typeof(side["valid"]) == "boolean",
                side["cost_unknown"].astext.is_distinct_from("true"),
                func.btrim(side["model"].astext) != "",
                side["elapsed_ms"].astext.regexp_match("^[0-9]+$"),
            )
            for side in (baseline, candidate)
        ),
        func.jsonb_typeof(baseline["output"]) == "object",
        baseline["output"] != _json({}),
        or_(
            and_(
                func.jsonb_typeof(candidate["output"]) == "object", candidate["output"] != _json({})
            ),
            and_(
                report["mode"].astext == "provider",
                candidate.contains(_json({"valid": False, "output": None})),
                func.jsonb_typeof(candidate["reason"]) == "string",
                candidate["reason"].astext.regexp_match("[^[:space:]]"),
                task.id.in_(select(_refusals.c.task_id)),
            ),
        ),
    )


def _verified_state(task: Any) -> ColumnElement[str]:
    """仅由历史任务集合调用，禁止在列表或关联查询中逐行展开大字段。"""
    spec = task.input_manifest["semantic_inputs"]
    evidence = case(
        (
            and_(task.kind.in_(("live.summary", "live.analysis")), spec["code"].astext == "PT-010"),
            case(
                (spec["summary_stage"].astext == "chapters", _summary(task, chapters=True)),
                else_=_summary(task, chapters=False),
            ),
        ),
        (
            and_(
                task.kind == "live_segment.asr",
                task.result_manifest["empty_recovery"].astext == "still_empty",
            ),
            _empty_asr(task),
        ),
        (or_(task.kind == "prompt.test", task.kind.like("prompt.test.%")), _review(task)),
        else_=False,
    )
    return case(
        (task.state != "PARTIAL_SUCCESS", task.state),
        (and_(evidence, _clear(task)), "SUCCESS"),
        else_=task.state,
    )


# 直播、通知与任务中心共用同一批历史证据。显式物化避免 PostgreSQL
# 将单次引用的 CTE 内联到外层任务的相关子查询，重复核验正文和费用。
_owner = aliased(Task, name="delivery_owner")
_verified = _verified_state(_owner) == "SUCCESS"


def _confirmed_tasks(scope: ColumnElement[bool]) -> CTE:
    return (
        select(_owner.id)
        .where(_owner.state == _PARTIAL, scope, _verified)
        .cte()
        .prefix_with("MATERIALIZED")
    )


_confirmed = _confirmed_tasks(true())


def _state_in(task: Any, confirmed: CTE) -> ColumnElement[str]:
    return case(
        (and_(task.state == _PARTIAL, task.id.in_(select(confirmed.c.id))), "SUCCESS"),
        else_=task.state,
    )


def delivery_state(task: Any = Task) -> ColumnElement[str]:
    """支持 Task 和 aliased(Task)。只为历史部分完成核验交付，其他状态直接沿用。"""
    return _state_in(task, _confirmed)


center_state = delivery_state


def _recovery_columns(pairs: CTE, with_target: bool) -> list[ColumnElement[Any]]:
    # 聚合、搜索和通知保留原去重粒度。仅详情需要核对一条实际可导航的交付。
    columns: list[ColumnElement[Any]] = [pairs.c.task_id, pairs.c.same_workflow]
    if with_target:
        columns.append(pairs.c.later_id)
    return columns


def _expanded_topics(pairs: CTE, *, with_target: bool) -> CTE:
    """PT-003 在同一基线上等到新段时会扩窗。只认原窗口的有序前缀及实际发布凭据。"""
    failed, success = aliased(TaskAttempt), aliased(TaskAttempt)
    previous, published = aliased(AgentRun), aliased(AgentRun)
    before, after = previous.input_manifest, published.input_manifest
    first = _safe_array(before["anchors"]["hashes"])
    second = _safe_array(after["anchors"]["hashes"])
    n, m = func.jsonb_array_length(first), func.jsonb_array_length(second)
    hashes = func.jsonb_array_elements_text(second).table_valued(
        column("value", Text), with_ordinality="ordinality"
    )
    position = cast(hashes.c.ordinality - 1, Integer)
    # JSONB 包含不检查顺序及重复，逐位对照后再核对有效且唯一的摘要数量。
    matching = (
        select(func.count(hashes.c.value.distinct()))
        .where(
            hashes.c.value.regexp_match("^[0-9a-f]{64}$"),
            or_(position >= n, func.jsonb_array_element_text(first, position) == hashes.c.value),
        )
        .correlate(previous, published)
        .scalar_subquery()
    )
    version = DocumentVersion
    inputs = (
        select(func.jsonb_agg(VersionInput.input_version_id))
        .where(
            VersionInput.version_id == version.id, VersionInput.role.in_(("raw_asr", "corrected"))
        )
        .correlate(version)
        .scalar_subquery()
    )
    # 按已发布版本的少量引用逐条查主键，避免为每个窗口扫描全库原文。
    source = (
        select(SourceAnchor.source_version_id)
        .where(SourceAnchor.id == VersionCitation.anchor_id)
        .correlate(VersionCitation)
        .scalar_subquery()
    )
    citations = (
        select(func.count(source.distinct()))
        .select_from(VersionCitation)
        .where(
            VersionCitation.version_id == version.id,
            after["input_version_ids"].has_key(cast(source, Text)),
        )
        .correlate(version, published)
        .scalar_subquery()
    )
    return (
        select(*_recovery_columns(pairs, with_target))
        .select_from(pairs)
        .join(LiveSession, LiveSession.content_id == pairs.c.content_id)
        .join(failed, failed.task_id == pairs.c.task_id)
        .join(previous, previous.task_attempt_id == failed.id)
        .join(success, success.task_id == pairs.c.later_id)
        .join(published, published.task_attempt_id == success.id)
        .join(version, version.id == pairs.c.version_id)
        .join(Document, Document.id == version.document_id)
        .where(
            pairs.c.topic,
            pairs.c.direct.is_not(True),
            LiveSession.id == pairs.c.session_id,
            failed.state == "FAILED",
            success.state == "SUCCEEDED",
            ~select(TaskAttempt.id)
            .where(
                TaskAttempt.task_id == pairs.c.task_id, TaskAttempt.attempt_no > failed.attempt_no
            )
            .exists(),
            previous.state == "FAILED",
            published.state == "VALIDATED",
            previous.agent_kind == "PT-003",
            published.agent_kind == "PT-003",
            before["base_version_ref"] == pairs.c.base,
            after["base_version_ref"] == pairs.c.base,
            func.jsonb_array_length(_safe_array(before["prompt_version_ids"])) == 3,
            before["prompt_version_ids"] == after["prompt_version_ids"],
            n > 0,
            m > n,
            before["anchors"]["count"] == func.to_jsonb(n),
            after["anchors"]["count"] == func.to_jsonb(m),
            matching == m,
            func.jsonb_array_length(_safe_array(before["input_version_ids"])) >= n,
            after["input_version_ids"].contains(before["input_version_ids"]),
            version.agent_run_id == published.id,
            version.origin == "ai",
            version.schema_version == "timeline-live-v1",
            version.payload["simulated"] == _json(False),
            func.coalesce(func.to_jsonb(version.parent_version_id), _json(None)) == pairs.c.base,
            Document.content_id == pairs.c.content_id,
            Document.kind == "timeline",
            Document.state == "active",
            cast(inputs, JSONB)
            .concat(func.jsonb_build_array(version.parent_version_id))
            .contains(after["input_version_ids"]),
            citations == m,
        )
        .distinct()
        .cte()
    )


def _recovered_tasks(
    confirmed: CTE, scope: ColumnElement[bool], *, with_target: bool = False
) -> CTE:
    """只在失败任务和同范围的后继任务间核对恢复证据。"""
    task = Task
    later = aliased(Task)
    stage = task_stage_expr(task)
    prior = task.input_manifest["semantic_inputs"]
    new = later.input_manifest["semantic_inputs"]
    source = cast(task.id, Text)
    explicit = or_(
        later.rerun_of_task_id == task.id,
        later.result_manifest["source_task_id"].astext == source,
        new["recovered_from_task_id"].astext == source,
        new["page_excerpt_after"].astext == source,
    )
    same_scope = and_(
        task.input_manifest["scope_key"].astext != "",
        later.input_manifest["scope_key"].astext == task.input_manifest["scope_key"].astext,
    )
    # PT-003 的 scope_key 是整个场次。新任务优先核对去掉 fence 的窗口摘要。
    window = task.input_manifest["topic_window_hash"].astext
    next_window = later.input_manifest["topic_window_hash"].astext
    same_window = or_(
        explicit,
        new["excerpt_after"].astext == source,
        and_(window != "", window == next_window),
        and_(
            or_(window.is_(None), next_window.is_(None)),
            or_(
                *(
                    and_(prior[k].astext != "", prior[k].astext == new[k].astext)
                    for k in ("digest", "batch_hash")
                )
            ),
        ),
    )
    versions = later.result_manifest["result_version_ids"]
    expanded_window = and_(
        task.kind == "live.topics",
        later.kind == task.kind,
        task.control_reason == "ANALYSIS_FAILED",
        later.state == "SUCCESS",
        later.control_reason.is_(None),
        prior["code"].astext == "PT-003",
        new["code"].astext == "PT-003",
        prior["session_id"] == new["session_id"],
        task.input_manifest["scope_key"] == prior["session_id"],
        later.input_manifest["scope_key"] == new["session_id"],
        prior["base"] == new["base"],
        func.jsonb_array_length(_safe_array(versions)) == 1,
    )
    # 跨摘要的旧自动分页必须已经逐条核过原文锚点和原稿、校对版本。
    # 回执仅定位候选，仍须重新核对费用、报告交付和当前版本。
    receipt = (
        select(AuditLog.id)
        .join(Document, Document.current_version_id == _uuid(AuditLog.changes["version"].astext))
        .where(
            AuditLog.operation == "summary.verified_legacy_page",
            AuditLog.actor == "operator",
            AuditLog.object_id == task.id,
            AuditLog.changes["revision"] == func.to_jsonb(task.revision),
            AuditLog.changes["publisher"].astext == cast(later.id, Text),
            AuditLog.changes["version"].astext == versions[0].astext,
            Document.content_id == task.content_id,
            Document.kind == "report",
            Document.state == "active",
        )
        .correlate(task, later)
        .exists()
    )
    # 先按来源、范围与输入缩小到候选对，再核验少数缺显式来源的整场报告。
    # 避免列表、通知及统计对每条任务重复关联同场历史和冻结正文。
    matches = (
        select(
            task.id.label("task_id"),
            later.id.label("later_id"),
            (later.workflow_run_id == task.workflow_run_id).label("same_workflow"),
            task.content_id,
            (stage == "live.topics").label("topic"),
            prior["base"].label("base"),
            _uuid(prior["session_id"].astext).label("session_id"),
            _uuid(versions[0].astext).label("version_id"),
            case(
                (stage == "live.topics", same_window),
                else_=or_(stage != "live.summary", explicit),
            ).label("direct"),
        )
        .join(later, later.content_id == task.content_id)
        .where(
            task.state == _FAILED,
            scope,
            _clear(task),
            later.created_at > task.created_at,
            task_stage_expr(later) == stage,
            _state_in(later, confirmed) == "SUCCESS",
            _clear(later),
            or_(
                and_(stage.not_in(("live.summary", "live.topics")), or_(same_scope, explicit)),
                and_(
                    stage == "live.topics",
                    prior["timeline_rebuild"].astext.is_not_distinct_from(
                        new["timeline_rebuild"].astext
                    ),
                    or_(same_window, expanded_window),
                ),
                and_(
                    stage == "live.summary",
                    prior["session_id"].astext == new["session_id"].astext,
                    # 缺项登记只接续下一组，不能凭 source_task_id 提前宣告恢复。
                    # 仍要等同场、同基线的报告实际发布。
                    or_(
                        new["continue_detail"].astext.is_distinct_from("true"),
                        versions[0].astext.is_not(None),
                    ),
                    or_(
                        and_(
                            prior["digest"].astext == new["digest"].astext,
                            prior["base"].astext.is_not_distinct_from(new["base"].astext),
                        ),
                        and_(
                            prior["summary_stage"].astext.is_(None),
                            versions[0].astext.is_not(None),
                            prior["code"].astext == "PT-010",
                            receipt,
                            ~func.coalesce(explicit, False),
                        ),
                    ),
                ),
            ),
        )
        .cte()
        .prefix_with("MATERIALIZED")
    )
    # 同一失败可能匹配多个显式补救及后续发布。只有仍缺恢复证据的范围
    # 才需要读取正式报告。跨工作流的补救不能替代本工作流的核验。
    direct = (
        select(*_recovery_columns(matches, with_target))
        .where(matches.c.direct.is_(True))
        .distinct()
        .cte()
    )
    covered = (
        select(direct.c.task_id)
        .where(
            direct.c.task_id == matches.c.task_id,
            or_(direct.c.same_workflow.is_(True), matches.c.same_workflow.is_not(True)),
        )
        .correlate(matches)
        .exists()
    )
    remaining = (
        select(matches.c.task_id, matches.c.same_workflow, matches.c.later_id)
        .where(~matches.c.topic, matches.c.direct.is_not(True), ~covered)
        .cte()
    )
    # 多个失败可对应同一个发布任务。先去重再校验，避免每个匹配对重读大快照。
    candidates = select(remaining.c.later_id).distinct().cte().prefix_with("MATERIALIZED")
    published = (
        select(candidates.c.later_id)
        .where(
            select(later.id)
            .where(later.id == candidates.c.later_id, _summary(later, chapters=False))
            .correlate(candidates)
            .exists()
        )
        .cte()
        .prefix_with("MATERIALIZED")
    )
    expanded = _expanded_topics(matches, with_target=with_target)
    return union_all(
        select(*_recovery_columns(expanded, with_target)),
        select(*_recovery_columns(direct, with_target)),
        select(*_recovery_columns(remaining, with_target)).where(
            remaining.c.later_id.in_(select(published.c.later_id))
        ),
    ).cte()


_recovered = _recovered_tasks(_confirmed, true())


def verified_exception(task: Any, *findings: str) -> ColumnElement[bool]:
    return and_(
        task.state == "FAILED",
        evidence(task, *findings),
        task.id.not_in(select(_pending.c.task_id)),
        task.id.not_in(
            select(receipts.c.task_id).where(receipts.c.publisher.in_(select(_pending.c.task_id)))
        ),
    )


def _resolved_in(task: Any, recovered: CTE, *, same_workflow: bool = False) -> ColumnElement[bool]:
    ids = select(recovered.c.task_id)
    if same_workflow:
        ids = ids.where(recovered.c.same_workflow)
        return and_(task.state == "FAILED", task.id.in_(ids))
    verified = verified_exception(task, "BACKFILLED")
    return and_(task.state == "FAILED", or_(task.id.in_(ids), verified))


def recovered_failure_clause(
    task: Any = Task, *, same_workflow: bool = False
) -> ColumnElement[bool]:
    """原失败仍可查。新一次的无关分页、另一输入版本和未对账结果不能覆盖它。"""
    return _resolved_in(task, _recovered, same_workflow=same_workflow)


def content_delivery(
    contents: Sequence[PyUUID | BindParameter[PyUUID]],
) -> tuple[ColumnElement[str], ColumnElement[bool]]:
    """为已选场次创建一组共享证据。后继须同内容，不能限于同页任务。"""
    confirmed = _confirmed_tasks(_owner.content_id.in_(contents))
    recovered = _recovered_tasks(confirmed, Task.content_id.in_(contents))
    return _state_in(Task, confirmed), _resolved_in(Task, recovered)


async def read_delivery(db: AsyncSession, tasks: list[Task]) -> tuple[set[PyUUID], set[PyUUID]]:
    """只为本页需要投影的行读取证据。原 ORM 对象不赋值，防止查询导致回写。"""
    ids = [t.id for t in tasks if t.state in ("FAILED", "PARTIAL_SUCCESS")]
    if not ids:
        return set(), set()
    failed = [t.id for t in tasks if t.state == "FAILED"]
    owner_scope: ColumnElement[bool] = _owner.id.in_(ids)
    if failed:
        # 分页、搜索和详情都可能只返回原失败。后继不一定在当前页，按原任务内容取全。
        contents = select(Task.content_id).where(Task.id.in_(failed))
        owner_scope = or_(owner_scope, _owner.content_id.in_(contents))
    confirmed = _confirmed_tasks(owner_scope)
    resolved_clause = (
        _resolved_in(Task, _recovered_tasks(confirmed, Task.id.in_(failed))) if failed else false()
    )
    rows = await db.execute(
        select(Task.id, _state_in(Task, confirmed), resolved_clause).where(Task.id.in_(ids))
    )
    delivered, recovered = set[PyUUID](), set[PyUUID]()
    for task_id, state, resolved in rows:
        if state == "SUCCESS":
            delivered.add(task_id)
        if resolved:
            recovered.add(task_id)
    return delivered, recovered


async def read_detail_delivery(
    db: AsyncSession, task: Task
) -> tuple[set[PyUUID], set[PyUUID], PyUUID | None]:
    """在详情快照中复用同一次恢复核验。隐藏的后继仍可证明交付，但不能暴露编号。"""
    if task.state != "FAILED" or not task.content_id:
        delivered, recovered = await read_delivery(db, [task])
        return delivered, recovered, None

    confirmed = _confirmed_tasks(_owner.content_id == task.content_id)
    pairs = _recovered_tasks(confirmed, Task.id == task.id, with_target=True)
    targets = union_all(
        select(pairs.c.later_id),
        select(receipts.c.publisher)
        .join(Task, Task.id == receipts.c.task_id)
        .where(
            Task.id == task.id,
            receipts.c.finding == "BACKFILLED",
            verified_exception(Task, "BACKFILLED"),
        ),
    ).subquery()
    successor = aliased(Task)
    # 同一工作流的后继优先，避免把另一个工作流的分章补齐当成本轮正式发布。
    priority = (
        [(successor.workflow_run_id == task.workflow_run_id).desc().nulls_last()]
        if task.workflow_run_id
        else []
    )
    target = (
        select(successor.id)
        .join(targets, targets.c.later_id == successor.id)
        .join(LiveSession, LiveSession.content_id == successor.content_id)
        .where(
            successor.id != task.id,
            successor.content_id == task.content_id,
            visible("task", successor.id),
            visible("live", LiveSession.id),
        )
        .order_by(*priority, successor.created_at, successor.id)
        .limit(1)
        .scalar_subquery()
    )
    resolved, key = (
        await db.execute(select(_resolved_in(Task, pairs), target).where(Task.id == task.id))
    ).one()
    return set(), {task.id} if resolved else set(), key if resolved else None
