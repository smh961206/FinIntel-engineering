"""仅复用完整终态的 AI 投影。详情可见性、录制、媒体占用和删除保护始终现查。"""

from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.heartbeat import count_activity, measure_activity
from finintel.live_health import StageHealth
from finintel.processing_results import ProcessingSnapshot
from finintel.timeline.progress import LiveAnalysisProgress

# 所有查询均在详情的 REPEATABLE READ 事务内执行。按物理行版本核验增删改，
# 不依赖 updated_at 或任务总数。行移动会保守地重算。只投影摘要，不传送正文。
# 新增终态数据来源须同时登记版本依赖，未完成、异常和有时效的等待投影不复用。
_SCOPE = """
WITH jobs AS MATERIALIZED (SELECT id FROM finintel.tasks WHERE content_id = :content),
attempts AS MATERIALIZED (
 SELECT id FROM finintel.task_attempts WHERE task_id IN (SELECT id FROM jobs)),
docs AS MATERIALIZED (
 SELECT id,kind,current_version_id FROM finintel.documents WHERE content_id = :content
 OR id IN (SELECT raw_document_id FROM finintel.transcript_segments WHERE content_id = :content)
),
versions AS MATERIALIZED (
 SELECT id,agent_run_id,document_id FROM finintel.document_versions
 WHERE document_id IN (SELECT id FROM docs) OR id IN (SELECT current_version_id FROM docs)
),
timelines AS MATERIALIZED (
 SELECT current_version_id AS id FROM docs WHERE kind = 'timeline'
 UNION
 SELECT id FROM versions WHERE document_id IN (SELECT id FROM docs WHERE kind = 'timeline')
 AND EXISTS (
  SELECT 1 FROM finintel.tasks WHERE content_id=:content AND kind='live.topics'
  AND (control_reason='ANALYSIS_FAILED' OR state='CANCELLED')
 )
),
inputs AS MATERIALIZED (
 SELECT current_version_id AS id FROM docs WHERE kind = 'transcript'
 UNION SELECT id FROM timelines
),
agents AS MATERIALIZED (
 SELECT id FROM finintel.agent_runs WHERE task_attempt_id IN (SELECT id FROM attempts)
 OR id IN (SELECT agent_run_id FROM versions)
),
tools AS MATERIALIZED (
 SELECT id FROM finintel.tool_calls WHERE agent_run_id IN (SELECT id FROM agents)),
reservations AS MATERIALIZED (
 SELECT id FROM finintel.usage_reservations WHERE agent_run_id IN (SELECT id FROM agents)
 OR tool_call_id IN (SELECT id FROM tools)
)
"""
# 固定表名与范围。参数只绑定当前场次及内容。
_SOURCES = {
    "contents": "id = :content",
    "live_sessions": "content_id = :content",
    "recording_runs": "session_id = :session",
    "recording_gaps": "session_id = :session",
    "media_segments": (
        "run_id IN (SELECT id FROM finintel.recording_runs WHERE session_id = :session)"
    ),
    "transcript_segments": "content_id = :content",
    "tasks": "content_id = :content",
    "task_attempts": "task_id IN (SELECT id FROM jobs)",
    "agent_runs": "id IN (SELECT id FROM agents)",
    "tool_calls": "id IN (SELECT id FROM tools)",
    "usage_reservations": "id IN (SELECT id FROM reservations)",
    "usage_ledger": "reservation_id IN (SELECT id FROM reservations)",
    "audit_log": "operation IN ('live.exception_evidence.v1','summary.verified_legacy_page')",
    "settings": "key LIKE 'history.deleted.task.%' OR key LIKE 'task.exception.review.%'",
    "documents": "id IN (SELECT id FROM docs)",
    "document_versions": "id IN (SELECT id FROM versions)",
    "source_anchors": """source_version_id IN (SELECT id FROM versions)
        OR id IN (SELECT anchor_id FROM timelines t CROSS JOIN LATERAL (
            SELECT anchor_id FROM finintel.version_citations WHERE version_id=t.id OFFSET 0
        ) refs)""",
    "timeline_entries": """timeline_version_id IN (
        SELECT current_version_id FROM docs WHERE kind='timeline')""",
    "reports": "content_id = :content",
}
# 时间轴逐版累积，不扫描所有历史链接。扩窗恢复和被替代的主题还需核验旧版引用。
# 对有限版本按联合主键查找，OFFSET 0 保留参数化索引扫描，不截断证据。
_LINKS = {"version_inputs": "inputs", "version_citations": "timelines"}
_DIGEST = """sha256(convert_to(
    string_agg(loc::text || '/' || rev::text, ',' ORDER BY loc), 'UTF8'))"""
_STAMP = text(
    _SCOPE
    + "SELECT "
    + ", ".join(
        [
            *(
                f"""(SELECT {_DIGEST} FROM
           (SELECT ctid AS loc, xmin AS rev FROM finintel.{table} WHERE {scope}) evidence)"""
                for table, scope in _SOURCES.items()
            ),
            *(
                f"""(SELECT {_DIGEST} FROM {versions} v CROSS JOIN LATERAL (
            SELECT ctid AS loc, xmin AS rev FROM finintel.{table} WHERE version_id=v.id OFFSET 0
           ) evidence)"""
                for table, versions in _LINKS.items()
            ),
        ]
    )
)


@dataclass(frozen=True)
class Completed:
    stages: list[StageHealth]
    analysis: LiveAnalysisProgress
    results: ProcessingSnapshot


@dataclass(frozen=True)
class Entry:
    saved: float
    stamp: tuple[bytes | None, ...]
    value: Completed


async def _stamp(db: AsyncSession, session: UUID, content: UUID) -> tuple[bytes | None, ...]:
    with measure_activity("progress.stamp"):
        # 多层子计划估算偏高，长场实测 JIT 编译本身耗时约 700 ms。
        # 只影响本次只读事务，归还连接前自动恢复，绝不更改服务或连接池默认值。
        await db.execute(text("SET LOCAL jit = off"))
        return tuple((await db.execute(_STAMP, {"session": session, "content": content})).one())


class CompletedProgress:
    """每个 API 路由独立，最多八场。没有过期兜底或后台刷新。"""

    def __init__(self) -> None:
        self.entries: OrderedDict[tuple[UUID, UUID], Entry] = OrderedDict()

    async def read(self, db: AsyncSession, session: UUID, content: UUID) -> Completed | None:
        key = session, content
        old = self.entries.get(key)
        if old is None:
            return None
        if monotonic() - old.saved < 60 and await _stamp(db, session, content) == old.stamp:
            count_activity("progress.hit")
            return old.value
        if self.entries.get(key) is old:
            del self.entries[key]
        count_activity("progress.miss")
        return None

    async def save(self, db: AsyncSession, session: UUID, content: UUID, value: Completed) -> None:
        stamp = await _stamp(db, session, content)
        self.entries[session, content] = Entry(monotonic(), stamp, value)
        self.entries.move_to_end((session, content))
        if len(self.entries) > 8:
            self.entries.popitem(last=False)
