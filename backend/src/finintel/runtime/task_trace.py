"""任务追溯只读查询。每页在同一快照中完成可见性检查、计数及明细读取。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import cast, func, literal, select, true, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.ai.models import ASRAttemptEvidence, PromptRequestSnapshot
from finintel.ai.prompt_governance import DECISION_PROTOCOL, REPAIR_PROTOCOL, TOOL_RESULT_PREFIX
from finintel.db.base import UUIDType
from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    DocumentVersion,
    PromptTemplate,
    PromptVersion,
    Task,
    TaskAttempt,
    TaskDependency,
    ToolCall,
    UsageLedger,
    UsageReservation,
    VersionInput,
)
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.history import visible
from finintel.runtime.errors import InvalidTaskInput, TaskNotFound
from finintel.runtime.ledger_usage import cost_columns, cost_sources
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import task_charge_entries
from finintel.runtime.task_slice import slice_trace
from finintel.runtime.task_timeline import timeline
from finintel.runtime.trace_models import (
    PromptMessageKind,
    TaskCall,
    TaskCallCategory,
    TaskPrompt,
    TaskPromptMessage,
    TaskPromptSnapshot,
    TaskRelation,
    TaskRelationRole,
    TaskRun,
    TaskSupplierAttempt,
    TaskTimelinePoint,
    TaskTracePage,
    TraceSection,
)
from finintel.task_stages import task_stage, task_stage_expr


def _cursor(cursor: str) -> tuple[datetime, UUID]:
    stamp, key = cursor.split("|")
    at = datetime.fromisoformat(stamp)
    if at.tzinfo is None:
        raise ValueError
    return at, UUID(key)


def _supplier_attempts(value: object) -> tuple[TaskSupplierAttempt, ...]:
    """把原稿版本保存的调用证据投影为最小只读字段。"""
    if not isinstance(value, list):
        return ()
    projected: list[TaskSupplierAttempt] = []
    for raw in value:
        evidence = ASRAttemptEvidence.model_validate(raw)
        projected.append(
            TaskSupplierAttempt(
                role=evidence.role,
                preprocessing=evidence.preprocessing,
                provider_request_id=evidence.provider_request_id,
                outcome=evidence.outcome,
                duration_seconds=format(evidence.duration_seconds, "f"),
                amount=format(evidence.actual_cost, "f"),
                currency=evidence.cost_currency,
                input_tokens=evidence.usage.input_tokens,
                output_tokens=evidence.usage.output_tokens,
                audio_seconds=format(evidence.usage.audio_seconds, "f"),
                pages=evidence.usage.pages,
            )
        )
    return tuple(projected)


def _prompt_message_kind(role: str, content: str) -> PromptMessageKind:
    if role == "system":
        if content == DECISION_PROTOCOL:
            return "decision_protocol"
        if content.startswith(REPAIR_PROTOCOL):
            return "repair"
        return "instruction"
    if role == "assistant":
        return "previous_output"
    if role == "user" and content.startswith(TOOL_RESULT_PREFIX):
        return "tool_result"
    return "input"


def _prompt_snapshot(value: object | None) -> TaskPromptSnapshot | None:
    """只投影可校验的完整请求；旧记录和损坏值不伪装成已保存原文。"""
    if value is None:
        return None
    try:
        snapshot = PromptRequestSnapshot.model_validate(value)
    except ValueError:
        return None
    return TaskPromptSnapshot(
        messages=tuple(
            TaskPromptMessage(
                role=message.role,
                kind=_prompt_message_kind(message.role, message.content),
                content=message.content,
            )
            for message in snapshot.messages
        ),
        messages_hash=snapshot.messages_hash,
    )


def _call_category(service: str) -> TaskCallCategory:
    key = service.strip().lower()
    if key in {"asr", "audio", "audio_transcription", "speech", "speech_to_text"}:
        return "audio_transcription"
    if key in {"chat", "completion", "completions", "model", "responses", "analysis"}:
        return "model"
    return "other"


def _business_role(
    current_kind: str,
    current_stage: str,
    target_kind: str,
    target_stage: str | None,
    relation: str,
) -> TaskRelationRole | None:
    """只给已确认的文字处理链路赋予业务名称，其他依赖保留技术方向。"""
    if relation in {"original", "rerun"}:
        return None
    target = target_stage or target_kind
    current = current_stage or current_kind
    is_asr = current_kind == "live_segment.asr"
    target_asr = target_kind == "live_segment.asr"
    is_correction = current_kind == "live_segment.correct"
    target_correction = target_kind == "live_segment.correct"
    is_reading = current_kind == "transcript.reading_layout"
    target_reading = target_kind == "transcript.reading_layout"
    is_timeline = current in {"live.topics", "timeline.delta"}
    target_timeline = target in {"live.topics", "timeline.delta"}
    is_entity = current_kind == "live_segment.classify_entities"
    target_entity = target_kind == "live_segment.classify_entities"
    is_partial = current_kind == "live.partial_report"
    target_partial = target_kind == "live.partial_report"
    is_index = current_kind == "live.partial_report.index"
    target_index = target_kind == "live.partial_report.index"
    if is_asr and target_correction:
        return "correction"
    if is_correction and target_asr:
        return "source_transcript"
    if is_correction and target_reading:
        return "reading_layout"
    if is_correction and target_timeline:
        return "timeline"
    if is_reading and target_correction:
        return "source_corrections"
    if is_timeline and target_correction:
        return "source_corrections"
    if is_entity and target_correction:
        return "source_corrections"
    if is_correction and target_entity:
        return "entity_recognition"
    if is_partial and target_correction:
        return "source_corrections"
    if is_partial and target_asr:
        return "source_transcript"
    if is_partial and target_index:
        return "report_index"
    if is_index and target_partial:
        return "source_report"
    return None


def _task_version_ids(task: Task) -> list[UUID]:
    values: list[UUID] = []
    raw_ids = task.result_manifest.get("result_version_ids")
    if not isinstance(raw_ids, list):
        return values
    for raw in raw_ids:
        try:
            values.append(UUID(raw))
        except (TypeError, ValueError):
            continue
    return values


def _summary_group(task: Task) -> tuple[str, str] | None:
    """只按冻结场次、输入摘要与提示词识别同一次下播总结生成组。"""
    if task.kind != "live.summary":
        return None
    scope = task.input_manifest.get("scope_key")
    data = task.input_manifest.get("semantic_inputs")
    if not isinstance(scope, str) or not scope or not isinstance(data, dict):
        return None
    digest = data.get("digest")
    if data.get("code") != "PT-010" or not isinstance(digest, str) or not digest:
        return None
    return scope, digest


def _source_run_ids(task: Task) -> list[UUID]:
    raw = task.result_manifest.get("source_runs")
    if not isinstance(raw, list):
        return []
    values: list[UUID] = []
    for item in raw:
        try:
            values.append(UUID(str(item)))
        except ValueError:
            continue
    return values


def _auxiliary_input_version_ids(task: Task) -> list[UUID]:
    """辅助任务只从冻结输入声明中取可核验来源版本，不扫描原始正文。"""

    data = task.input_manifest.get("semantic_inputs")
    if not isinstance(data, dict):
        return []
    value: object = None
    if task.kind == "live_segment.classify_entities":
        sample = data.get("sample")
        if isinstance(sample, dict):
            value = sample.get("corrected_version_id")
    elif task.kind == "live.partial_report.index":
        value = data.get("version_id")
    try:
        return [UUID(value)] if isinstance(value, str) else []
    except ValueError:
        return []


async def _relations(
    db: AsyncSession, task_id: UUID, limit: int, cursor: str | None
) -> TaskTracePage:
    task = await db.get(Task, task_id)
    if task is None:
        return TaskTracePage(items=[], next_cursor=None, total_count=0)
    parts = [
        select(
            literal("upstream").label("relation"), TaskDependency.depends_on_id.label("target")
        ).where(TaskDependency.task_id == task_id),
        select(literal("downstream"), TaskDependency.task_id).where(
            TaskDependency.depends_on_id == task_id
        ),
        select(literal("original"), Task.rerun_of_task_id).where(Task.id == task_id),
        select(literal("rerun"), Task.id).where(Task.rerun_of_task_id == task_id),
    ]
    if group := _summary_group(task):
        scope, digest = group
        sibling = aliased(Task)
        parts.append(
            select(literal("related"), sibling.id).where(
                sibling.id != task_id,
                sibling.kind == "live.summary",
                sibling.content_id == task.content_id,
                sibling.input_manifest["scope_key"].astext == scope,
                sibling.input_manifest["semantic_inputs"]["code"].astext == "PT-010",
                sibling.input_manifest["semantic_inputs"]["digest"].astext == digest,
            )
        )
    source_runs = _source_run_ids(task)
    if source_runs:
        parts.append(
            select(literal("upstream"), TaskAttempt.task_id)
            .select_from(AgentRun)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(AgentRun.id.in_(source_runs), TaskAttempt.task_id != task_id)
        )
    owner_runs = (
        select(AgentRun.id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(TaskAttempt.task_id == task_id)
    )
    downstream_sources = (
        func.jsonb_array_elements_text(Task.result_manifest["source_runs"])
        .table_valued("value")
        .lateral()
    )
    parts.append(
        select(literal("downstream"), Task.id)
        .select_from(Task)
        .join(downstream_sources, true())
        .where(
            Task.id != task_id,
            cast(downstream_sources.c.value, UUIDType).in_(owner_runs),
        )
    )
    version_ids = _task_version_ids(task)
    input_version_ids = _auxiliary_input_version_ids(task)
    if version_ids:
        # 版本输入是文字处理链路的业务事实。以输入版本的产出任务补足扫描器未写
        # TaskDependency 的关系，反向同样从版本引用得到消费任务。任务产出的版本
        # 以 AgentRun 或任务结果清单确认；本地直通和音频时间校正等系统修订没有
        # 任务执行记录，沿父版本链越过这些修订找到产出任务，并让原任务看到消费
        # 校正修订的下游任务。人工修订不冒充任务产物，不继续追溯。
        run_producers = (
            select(
                DocumentVersion.id.label("version_id"),
                TaskAttempt.task_id.label("task_id"),
            )
            .select_from(DocumentVersion)
            .join(AgentRun, AgentRun.id == DocumentVersion.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        )
        manifest_versions = (
            func.jsonb_array_elements_text(Task.result_manifest["result_version_ids"])
            .table_valued("value")
            .lateral()
        )
        manifest_producers = (
            select(
                cast(manifest_versions.c.value, UUIDType).label("version_id"),
                Task.id.label("task_id"),
            )
            .select_from(Task)
            .join(manifest_versions, true())
        )
        producers = (
            union_all(run_producers, manifest_producers)
            .cte(name="direct_version_producers")
            .prefix_with("MATERIALIZED")
        )
        upstream_lineage = (
            select(
                VersionInput.input_version_id.label("version_id"),
                VersionInput.input_version_id.label("current_id"),
                literal(0).label("depth"),
            )
            .where(VersionInput.version_id.in_(version_ids))
            .distinct()
            .cte(name="upstream_version_lineage", recursive=True)
        )
        upstream_lineage = upstream_lineage.union(
            select(
                upstream_lineage.c.version_id,
                DocumentVersion.parent_version_id.label("current_id"),
                (upstream_lineage.c.depth + 1).label("depth"),
            )
            .join(DocumentVersion, DocumentVersion.id == upstream_lineage.c.current_id)
            .where(
                upstream_lineage.c.depth < 32,
                DocumentVersion.parent_version_id.is_not(None),
                DocumentVersion.origin == "system",
                DocumentVersion.agent_run_id.is_(None),
                ~select(producers.c.version_id)
                .where(
                    producers.c.version_id == DocumentVersion.id,
                )
                .exists(),
            )
        )
        upstream_links = (
            select(
                literal("upstream").label("relation"),
                producers.c.task_id.label("target"),
            )
            .select_from(upstream_lineage)
            .join(
                producers,
                producers.c.version_id == upstream_lineage.c.current_id,
            )
            .where(producers.c.task_id != task_id)
        )

        downstream_lineage = (
            select(
                DocumentVersion.id.label("version_id"),
                DocumentVersion.id.label("current_id"),
                literal(0).label("depth"),
            )
            .where(DocumentVersion.id.in_(version_ids))
            .cte(name="downstream_version_lineage", recursive=True)
        )
        child = aliased(DocumentVersion)
        downstream_lineage = downstream_lineage.union(
            select(
                downstream_lineage.c.version_id,
                child.id.label("current_id"),
                (downstream_lineage.c.depth + 1).label("depth"),
            )
            .join(child, child.parent_version_id == downstream_lineage.c.current_id)
            .where(
                downstream_lineage.c.depth < 32,
                child.origin == "system",
                child.agent_run_id.is_(None),
                ~select(producers.c.version_id)
                .where(
                    producers.c.version_id == child.id,
                )
                .exists(),
            )
        )
        downstream_links = (
            select(
                literal("downstream").label("relation"),
                producers.c.task_id.label("target"),
            )
            .select_from(downstream_lineage)
            .join(
                VersionInput,
                VersionInput.input_version_id == downstream_lineage.c.current_id,
            )
            .join(producers, producers.c.version_id == VersionInput.version_id)
            .where(producers.c.task_id != task_id)
        )
        parts.extend([upstream_links, downstream_links])
        parts.append(
            select(literal("downstream"), Task.id).where(
                Task.kind == "live.partial_report.index",
                Task.input_manifest["semantic_inputs"]["version_id"].astext.in_(
                    [str(value) for value in version_ids]
                ),
            )
        )
    if input_version_ids:
        parts.append(
            select(literal("upstream"), TaskAttempt.task_id)
            .select_from(DocumentVersion)
            .join(AgentRun, AgentRun.id == DocumentVersion.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(
                DocumentVersion.id.in_(input_version_ids),
                TaskAttempt.task_id != task_id,
            )
        )
        input_versions = (
            func.jsonb_array_elements_text(Task.result_manifest["result_version_ids"])
            .table_valued("value")
            .lateral()
        )
        parts.append(
            select(literal("upstream"), Task.id)
            .select_from(Task)
            .join(input_versions, true())
            .where(
                cast(input_versions.c.value, UUIDType).in_(input_version_ids),
                Task.id != task_id,
            )
        )
    raw_links = union_all(*parts).subquery()
    links = select(raw_links.c.relation, raw_links.c.target).distinct().subquery()
    query = (
        select(
            Task.id,
            Task.kind,
            task_stage_expr().label("stage"),
            Task.state,
            links.c.relation,
        )
        .join(links, links.c.target == Task.id)
        .where(visible("task", Task.id))
        .order_by(links.c.relation, Task.id)
    )
    total = await count_matches(db, query)
    if cursor is not None:
        try:
            relation, key = cursor.split("|")
            if relation not in ("upstream", "downstream", "related", "original", "rerun"):
                raise ValueError
            query = query.where(tuple_(links.c.relation, Task.id) > (relation, UUID(key)))
        except ValueError as exc:
            raise InvalidTaskInput("任务关联游标无效") from exc
    rows = (await db.execute(query.limit(limit + 1))).mappings().all()
    current_stage = task_stage(task.kind, task.input_manifest)
    items = [
        TaskRelation.model_validate(
            {
                **row,
                "business_role": _business_role(
                    task.kind,
                    current_stage,
                    row["kind"],
                    row["stage"],
                    row["relation"],
                ),
            }
        )
        for row in rows[:limit]
    ]
    after = f"{items[-1].relation}|{items[-1].id}" if len(rows) > limit else None
    return TaskTracePage(items=[*items], next_cursor=after, total_count=total)


async def _calls(db: AsyncSession, task_id: UUID, limit: int, cursor: str | None) -> TaskTracePage:
    entry = task_charge_entries([task_id]).c
    # 以唯一请求为单位分页，再为本页读取用量，避免同一笔调用多次入账时重复计数。
    columns = (
        entry.id,
        entry.run_id,
        entry.created_at,
        entry.attempt_no,
        entry.state,
        entry.currency,
        entry.provider,
        entry.model_id,
        entry.service,
        entry.tool_call_id,
    )
    charges = (
        select(
            *columns,
            func.sum(entry.amount).label("amount"),
            *cost_columns(entry.amount, entry.cost_source),
        )
        .group_by(*columns)
        .subquery()
    )
    query = (
        select(
            charges,
            ToolCall.tool_name.label("tool"),
            AgentRun.model_snapshot["request_profile"].astext.label("profile"),
            AgentRun.model_snapshot["thinking"].astext.label("thinking"),
        )
        .outerjoin(AgentRun, AgentRun.id == charges.c.run_id)
        .outerjoin(ToolCall, ToolCall.id == charges.c.tool_call_id)
        .order_by(charges.c.created_at.desc(), charges.c.id.desc())
    )
    total = await count_matches(db, query)
    if cursor is not None:
        try:
            query = query.where(tuple_(charges.c.created_at, charges.c.id) < _cursor(cursor))
        except (ValueError, OverflowError) as exc:
            raise InvalidTaskInput("调用游标无效") from exc
    rows = (await db.execute(query.limit(limit + 1))).all()
    ids = [row.id for row in rows[:limit]]
    usage = UsageLedger.usage
    records = await db.execute(
        select(
            UsageLedger.reservation_id,
            usage["input_tokens"].astext,
            usage["output_tokens"].astext,
            usage["audio_seconds"].astext,
            usage["pages"].astext,
            usage["model_version"].astext,
            usage["cache_hit_input_tokens"].astext,
            usage["cache_miss_input_tokens"].astext,
        )
        .where(
            UsageLedger.reservation_id.in_(ids), usage["real_supplier_spend"].as_boolean().is_(True)
        )
        .order_by(UsageLedger.created_at, UsageLedger.id)
    )
    by_id: dict[UUID, dict[str, str]] = {}
    for key, inputs, outputs, seconds, pages, version, hit, miss in records:
        values = by_id.setdefault(key, {})
        for name, value in (
            ("input_tokens", inputs),
            ("output_tokens", outputs),
            ("pages", pages),
            ("hit", hit),
            ("miss", miss),
        ):
            if value and value.isascii() and value.isdecimal() and len(value) <= 15:
                values[name] = value
        if seconds and seconds.replace(".", "", 1).isdecimal():
            values["audio_seconds"] = seconds
        if version:
            values["model_version"] = version
    supplier_by_id: dict[UUID, tuple[TaskSupplierAttempt, ...]] = {}
    attempt_rows = await db.execute(
        select(UsageReservation.id, DocumentVersion.payload["attempts"])
        .join(DocumentVersion, DocumentVersion.agent_run_id == UsageReservation.agent_run_id)
        .where(
            UsageReservation.id.in_(ids),
            DocumentVersion.schema_version == "raw_asr.v1",
        )
        .order_by(DocumentVersion.created_at, DocumentVersion.id)
    )
    for reservation_id, attempts in attempt_rows:
        projected_attempts = _supplier_attempts(attempts)
        if projected_attempts:
            supplier_by_id[reservation_id] = projected_attempts
    prompt_by_id = {}
    for reservation_id, value in await db.execute(
        select(UsageReservation.id, UsageReservation.prompt_snapshot).where(
            UsageReservation.id.in_(ids)
        )
    ):
        if snapshot := _prompt_snapshot(value):
            prompt_by_id[reservation_id] = snapshot
    items: list[TaskCall | TaskRelation | TaskRun | TaskTimelinePoint] = []
    for row in rows[:limit]:
        data = by_id.get(row.id, {})
        items.append(
            TaskCall(
                request_profile=row.profile,
                thinking={"true": True, "false": False}.get(row.thinking),
                cache_hit_input_tokens=int(data["hit"]) if "hit" in data else None,
                cache_miss_input_tokens=int(data["miss"]) if "miss" in data else None,
                id=row.id,
                run_id=row.run_id,
                created_at=row.created_at,
                attempt_no=row.attempt_no,
                provider=row.provider,
                category=_call_category(row.service),
                model_id=row.model_id,
                service=row.service,
                tool=row.tool,
                state=row.state,
                currency=row.currency,
                cost_sources=cost_sources(row._mapping),
                estimated=row.cost_manual_upper_bound is not None or row.cost_estimated is not None,
                amount=format(row.amount, "f") if row.amount is not None else None,
                input_tokens=int(data["input_tokens"]) if "input_tokens" in data else None,
                output_tokens=int(data["output_tokens"]) if "output_tokens" in data else None,
                pages=int(data["pages"]) if "pages" in data else None,
                audio_seconds=data.get("audio_seconds"),
                model_version=data.get("model_version"),
                supplier_attempts=supplier_by_id.get(row.id, ()),
                prompt_snapshot=prompt_by_id.get(row.id),
            )
        )
    after = (
        f"{rows[limit - 1].created_at.isoformat()}|{rows[limit - 1].id}"
        if len(rows) > limit
        else None
    )
    return TaskTracePage(items=items, next_cursor=after, total_count=total)


async def _versions(
    db: AsyncSession, task_id: UUID, limit: int, cursor: str | None
) -> TaskTracePage:
    snapshot = AgentRun.model_snapshot
    query = (
        select(
            AgentRun.id,
            TaskAttempt.attempt_no,
            AgentRun.created_at,
            AgentRun.agent_kind,
            snapshot["provider"].astext.label("provider"),
            snapshot["model_id"].astext.label("model_id"),
            snapshot["config_version"].astext.label("config_version"),
            snapshot["runtime_revision"].astext.label("revision"),
            snapshot["request_profile"].astext.label("request_profile"),
            snapshot["thinking"].astext.label("thinking"),
            snapshot["policy_revision"].astext.label("policy_revision"),
            snapshot["simulated"].astext.label("simulated"),
        )
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(TaskAttempt.task_id == task_id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
    )
    total = await count_matches(db, query)
    if cursor is not None:
        try:
            query = query.where(tuple_(AgentRun.created_at, AgentRun.id) < _cursor(cursor))
        except (ValueError, OverflowError) as exc:
            raise InvalidTaskInput("版本游标无效") from exc
    rows = (await db.execute(query.limit(limit + 1))).all()
    ids = [row.id for row in rows[:limit]]
    prompts: dict[UUID, list[TaskPrompt]] = {}
    for run, version, template, code, revision in await db.execute(
        select(
            AgentPromptVersion.agent_run_id,
            PromptVersion.id,
            PromptTemplate.id,
            PromptTemplate.code,
            PromptVersion.revision,
        )
        .join(PromptVersion, PromptVersion.id == AgentPromptVersion.prompt_version_id)
        .join(PromptTemplate, PromptTemplate.id == PromptVersion.template_id)
        .where(AgentPromptVersion.agent_run_id.in_(ids), PromptTemplate.creator_id.is_(None))
        .order_by(AgentPromptVersion.position)
    ):
        prompts.setdefault(run, []).append(
            TaskPrompt(id=version, template_id=template, code=code, revision=revision)
        )
    versions: dict[UUID, set[str]] = {}
    for run, model in await db.execute(
        select(UsageReservation.agent_run_id, UsageLedger.usage["model_version"].astext)
        .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(UsageReservation.agent_run_id.in_(ids), UsageReservation.tool_call_id.is_(None))
        .distinct()
    ):
        if run and model:
            versions.setdefault(run, set()).add(model)
    items: list[TaskCall | TaskRelation | TaskRun | TaskTimelinePoint] = []
    for row in rows[:limit]:
        items.append(
            TaskRun(
                id=row.id,
                attempt_no=row.attempt_no,
                created_at=row.created_at,
                scene=row.agent_kind,
                request_profile=row.request_profile,
                thinking={"true": True, "false": False}.get(row.thinking),
                policy_revision=int(row.policy_revision)
                if row.policy_revision and row.policy_revision.isdecimal()
                else None,
                provider=row.provider,
                model_id=row.model_id,
                config_version=row.config_version,
                runtime_revision=int(row.revision)
                if row.revision and row.revision.isdecimal()
                else None,
                simulated=True
                if row.provider == "fake"
                else {"true": True, "false": False}.get(row.simulated),
                model_versions=sorted(versions.get(row.id, set())),
                prompts=prompts.get(row.id, []),
            )
        )
    after = (
        f"{rows[limit - 1].created_at.isoformat()}|{rows[limit - 1].id}"
        if len(rows) > limit
        else None
    )
    return TaskTracePage(items=items, next_cursor=after, total_count=total)


async def read_task_trace(
    database: Database, task_id: UUID, section: TraceSection, limit: int, cursor: str | None
) -> TaskTracePage:
    async with database.session() as db:
        await page_snapshot(db)
        state = await db.scalar(
            select(Task.state).where(Task.id == task_id, visible("task", Task.id))
        )
        if state is None:
            raise TaskNotFound("任务不存在")
        if section == "slice":
            return await slice_trace(db, task_id, limit, cursor)
        if section == "timeline":
            return await timeline(db, task_id, TaskState(state), limit, cursor)
        return await {"calls": _calls, "relations": _relations, "versions": _versions}[section](
            db, task_id, limit, cursor
        )
