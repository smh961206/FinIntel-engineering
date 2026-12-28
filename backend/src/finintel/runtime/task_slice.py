"""从单个转写或校对任务定位直播分片。只使用冻结的输入、输出和引用关系。"""

from typing import Any
from uuid import UUID

from sqlalchemy import Text, and_, case, cast, func, literal, or_, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement, Select

from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.history import visible
from finintel.live_health import WINDOW_SIZE
from finintel.runtime.errors import InvalidTaskInput, TaskNotFound
from finintel.runtime.task_context import task_segment_id, task_sequence
from finintel.runtime.task_delivery import center_state
from finintel.runtime.trace_models import TaskSliceItem, TaskSliceScope, TaskTracePage
from finintel.task_stages import STAGE_ORDER, STAGE_SOURCE_KINDS, task_stage_expr

ASR = "live_segment.asr"
CORRECTION = "live_segment.correct"
LAYOUT = "transcript.reading_layout"


async def _resolve(
    db: AsyncSession, task_id: UUID
) -> tuple[TaskSliceScope, UUID, TranscriptSegment | None]:
    row = (
        await db.execute(
            select(Task, LiveSession.id)
            .join(LiveSession, LiveSession.content_id == Task.content_id)
            .where(Task.id == task_id, visible("task", Task.id), visible("live", LiveSession.id))
        )
    ).one_or_none()
    if row is None:
        raise TaskNotFound("任务来源不可见")
    task, live_id = row
    inputs = task.input_manifest.get("semantic_inputs")
    content = task.content_id
    if not content or not isinstance(inputs, dict) or task.kind not in (ASR, CORRECTION):
        raise InvalidTaskInput("请从直播转写或校对任务查看同片追溯")
    segment = select(TranscriptSegment).where(TranscriptSegment.content_id == content)
    if task.kind == ASR:
        # 直播转写写入第 1 段。没有转写产物的失败任务仍可追查同片重试。
        sequence = task_sequence(task)
        if sequence is None or sequence > 2**63 - 1:
            raise InvalidTaskInput("缺少可核验的转写分片")
        part = 1
        line = await db.scalar(
            segment.where(
                TranscriptSegment.part_no == part, TranscriptSegment.sequence_no == sequence
            )
        )
    else:
        line = await db.scalar(segment.where(TranscriptSegment.id == task_segment_id(task)))
        if line is None:
            raise InvalidTaskInput("无法核对本场校对分片")
        sequence, part = line.sequence_no, line.part_no
    return (
        TaskSliceScope(
            source_task_id=task.id, live_session_id=live_id, part_no=part, sequence=sequence
        ),
        content,
        line,
    )


def _contains_id(values: ColumnElement[object], key: ColumnElement[UUID]) -> ColumnElement[bool]:
    # 旧清单可能缺字段或包含非法 UUID，拒绝将任意 JSON 强转成 UUID。
    return and_(func.jsonb_typeof(values) == "array", func.jsonb_exists(values, cast(key, Text)))


def _matches(
    scope: TaskSliceScope, content: UUID, line: TranscriptSegment | None
) -> Select[*tuple[Any, ...]]:
    data = Task.input_manifest["semantic_inputs"]
    correction = data["correction"]
    seq, part = scope.sequence, scope.part_no
    window = seq // WINDOW_SIZE
    core = data["window"].astext == str(window)
    windows = [str(window)]
    if seq and seq % WINDOW_SIZE == 0:
        windows.append(str(window - 1))
    if (seq + 1) % WINDOW_SIZE == 0:
        windows.append(str(window + 1))
    stage = task_stage_expr()
    segment_id = func.coalesce(correction["segment_id"].astext, data["segment_id"].astext)
    asr = and_(
        Task.kind == ASR,
        literal(part == 1),
        func.jsonb_typeof(data["sequence_no"]) == "number",
        data["sequence_no"].astext == str(seq),
        or_(data["part_no"].is_(None), data["part_no"].astext == "1"),
    )
    direct = or_(
        asr,
        and_(
            Task.kind == CORRECTION,
            literal(line is not None),
            segment_id == str(line.id if line else ""),
        ),
    )
    layout = and_(
        Task.kind == LAYOUT,
        literal(line is not None),
        data["part_no"].astext == str(part),
        data["window"].astext.in_(windows),
    )
    # 先由可见场次和业务阶段收窄候选。窗口序号只说明处理范围，邻窗必须有输入证据。
    candidates = (
        select(
            Task.id,
            Task.kind,
            stage.label("stage"),
            Task.result_manifest["result_version_ids"].label("outputs"),
            func.coalesce(correction["raw_version_id"].astext, data["raw_version_id"].astext).label(
                "raw"
            ),
            case((direct, "segment"), (and_(layout, core), "window"), (layout, "neighbor")).label(
                "scope"
            ),
        )
        .where(
            Task.content_id == content,
            visible("task", Task.id),
            Task.kind.in_(STAGE_SOURCE_KINDS),
            or_(data["content_id"].is_(None), data["content_id"].astext == str(content)),
            or_(
                data["session_id"].is_(None),
                data["session_id"].astext == str(scope.live_session_id),
            ),
            or_(
                direct,
                layout,
                and_(literal(line is not None), stage.in_(("live.topics", "live.summary"))),
            ),
        )
        .cte("slice_candidates")
    )
    c = candidates.c
    source = (
        select(
            DocumentVersion.id,
            DocumentVersion.revision,
            case((Document.kind == "raw_asr", "raw_asr"), else_="corrected").label("kind"),
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Document.content_id == content,
            or_(
                and_(
                    Document.id == (line.raw_document_id if line else None),
                    Document.kind == "raw_asr",
                ),
                and_(
                    Document.id == (line.corrected_document_id if line else None),
                    Document.kind == "transcript",
                ),
            ),
        )
        .cte("slice_versions")
    )
    s = source.c
    direct_versions = (
        select(
            c.id,
            s.id.label("version_id"),
            case(
                (s.kind == "raw_asr", case((c.kind == ASR, "output"), else_="input")),
                else_="output",
            ).label("role"),
        )
        .select_from(candidates)
        .join(
            source,
            or_(
                and_(c.kind == ASR, s.kind == "raw_asr", _contains_id(c.outputs, s.id)),
                and_(c.kind == CORRECTION, s.kind == "raw_asr", c.raw == cast(s.id, Text)),
                and_(c.kind == CORRECTION, s.kind == "corrected", _contains_id(c.outputs, s.id)),
            ),
        )
    )
    # 使用运行的冻结版本清单，不从正文、时间重叠、当前发布版或整场摘要猜测。
    runs = (
        select(c.id, s.id.label("version_id"), literal("input").label("role"))
        .select_from(candidates)
        .join(TaskAttempt, TaskAttempt.task_id == c.id)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(source, _contains_id(AgentRun.input_manifest["input_version_ids"], s.id))
        .where(c.stage.in_((LAYOUT, "live.topics", "live.summary")))
    )
    # 本地分段、汇编和历史任务可能没有新运行，沿结果版本核对；引用与输入分列。
    links = union_all(
        select(
            VersionInput.version_id.label("result_id"),
            s.id.label("version_id"),
            literal("input").label("role"),
        )
        .select_from(source)
        .join(VersionInput, VersionInput.input_version_id == s.id)
        .where(VersionInput.role.in_(("raw_asr", "corrected", "reading_source"))),
        select(VersionCitation.version_id, s.id, literal("citation"))
        .select_from(source)
        .join(SourceAnchor, SourceAnchor.source_version_id == s.id)
        .join(VersionCitation, VersionCitation.anchor_id == SourceAnchor.id)
        .where(or_(SourceAnchor.part_no.is_(None), SourceAnchor.part_no == part)),
    ).subquery()
    outputs = (
        select(c.id, links.c.version_id, links.c.role)
        .select_from(links)
        .join(DocumentVersion, DocumentVersion.id == links.c.result_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .join(candidates, _contains_id(c.outputs, links.c.result_id))
        .where(
            Document.content_id == content,
            or_(
                and_(c.stage == LAYOUT, Document.kind == "transcript", links.c.role == "input"),
                and_(c.stage == "live.topics", Document.kind == "timeline"),
                and_(c.stage == "live.summary", Document.kind == "report"),
            ),
        )
    )
    facts = direct_versions.union(runs, outputs).subquery()
    return (
        select(
            c.id,
            c.kind,
            c.stage,
            case(dict(zip(STAGE_ORDER, range(len(STAGE_ORDER)), strict=True)), value=c.stage).label(
                "rank"
            ),
            func.coalesce(
                c.scope, case((func.bool_or(facts.c.role == "citation"), "citation"), else_="input")
            ).label("match"),
            func.jsonb_agg(
                func.jsonb_build_object(
                    "id", s.id, "revision", s.revision, "kind", s.kind, "role", facts.c.role
                )
            )
            .filter(s.id.is_not(None))
            .label("versions"),
        )
        .select_from(candidates)
        .outerjoin(facts, facts.c.id == c.id)
        .outerjoin(source, s.id == facts.c.version_id)
        .where(or_(c.scope.in_(("segment", "window")), facts.c.id.is_not(None)))
        .group_by(c.id, c.kind, c.stage, c.scope)
    )


async def slice_trace(
    db: AsyncSession, task_id: UUID, limit: int, cursor: str | None
) -> TaskTracePage:
    scope, content, line = await _resolve(db, task_id)
    matches = _matches(scope, content, line).cte("slice_matches")
    m = matches.c
    query = select(matches).order_by(m.rank, m.id)
    if cursor is not None:
        try:
            owner, rank, key = cursor.split("|")
            if UUID(owner) != task_id or not 0 <= int(rank) < len(STAGE_ORDER):
                raise ValueError
            query = query.where(tuple_(m.rank, m.id) > (int(rank), UUID(key)))
        except ValueError as exc:
            raise InvalidTaskInput("同片追溯游标无效") from exc
    # 计数和分页共享一次证据聚合。游标后的空页也须核验来源和返回全量计数。
    stats = select(
        func.count(m.id).label("total"), func.bool_or(m.id == task_id).label("includes_source")
    ).subquery()
    page = query.limit(limit + 1).subquery()
    result = await db.execute(
        select(stats, page, center_state().label("state"))
        .select_from(stats)
        .outerjoin(page, literal(True))
        .outerjoin(Task, Task.id == page.c.id)
        .order_by(page.c.rank, page.c.id)
    )
    rows = result.mappings().all()
    if not rows[0]["includes_source"]:
        raise InvalidTaskInput("任务与分片来源不匹配")
    total = rows[0]["total"]
    items = []
    for row in rows[:limit]:
        if row["id"] is None:
            continue
        data = {key: row[key] for key in TaskSliceItem.model_fields}
        data["versions"] = sorted(
            data["versions"] or [], key=lambda v: (v["role"], v["kind"], v["revision"])
        )
        items.append(TaskSliceItem.model_validate(data))
    after = (
        f"{task_id}|{rows[limit - 1]['rank']}|{rows[limit - 1]['id']}"
        if len(rows) > limit
        else None
    )
    return TaskTracePage(slice_scope=scope, items=[*items], total_count=total, next_cursor=after)
