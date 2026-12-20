"""任务中心只读展示；只提取明确允许展示的业务字段。"""

from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Content,
    Creator,
    LiveSession,
    PlatformAccount,
    Task,
    TranscriptSegment,
)
from finintel.history import visible
from finintel.runtime.models import TaskContext
from finintel.search import contains, label_selected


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


def task_scope(task: Task, segment: TranscriptSegment | None = None) -> str | None:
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
            return (
                f"音频分片 #{sequence} · {_offset(start)}–{_offset(start + (samples + 15) // 16)}"
            )
        if sequence is not None:
            return f"音频分片 #{sequence}"
    if task.kind == "runtime.fake":
        mode = task.input_manifest.get("fake_mode")
        modes = {
            "success": "正常完成",
            "partial_success": "部分完成",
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
            return f"第 {part} 段 · 逐字稿处理窗口 #{window}"
    return None


def result_summary(task: Task) -> str | None:
    manifest = task.result_manifest
    if task.kind == "live_segment.correct":
        count = _number(manifest.get("accepted_edits"))
        if count is not None:
            return f"采纳 {count} 处校对修改"
    if task.kind == "live_segment.classify_entities":
        entities = manifest.get("entity_ids")
        if isinstance(entities, list) and all(isinstance(value, str) for value in entities):
            return f"登记 {len(entities)} 个实体关联"
    if task.kind == "live.partial_report.index":
        count = _number(manifest.get("chunk_count"))
        if count is not None:
            return f"登记 {count} 个报告索引分块"
    if task.kind == "transcript.reading_layout" and manifest.get("empty") is True:
        return "本次没有需要处理的目标内容"
    return None


async def read_task_contexts(db: AsyncSession, tasks: list[Task]) -> dict[UUID, TaskContext]:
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
    result = {}
    for task in tasks:
        subject = subjects.get(task.content_id) if task.content_id is not None else None
        segment_id = segment_ids[task.id]
        scope = task_scope(task, segments.get(segment_id) if segment_id is not None else None)
        summary = result_summary(task)
        simulated = task.result_manifest.get("simulated")
        if (
            subject is not None
            or scope is not None
            or summary is not None
            or isinstance(simulated, bool)
        ):
            result[task.id] = TaskContext(
                content_title=subject[1] if subject else None,
                creator_name=subject[2] if subject else None,
                live_session_id=subject[3] if subject and subject[3] in visible_sessions else None,
                platform=subject[4] if subject and subject[4] in ("bilibili", "douyin") else None,
                scope=scope,
                result_summary=summary,
                simulated=simulated if isinstance(simulated, bool) else None,
            )
    return result
