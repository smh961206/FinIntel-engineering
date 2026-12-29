"""录像补登只在新增正文就绪后触发整场修订。任务身份与费用沿用原工作流。"""

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import DocumentVersion, RecordingRun, Task
from finintel.live_health import reconciliation_clause
from finintel.live_policy import authorized_session
from finintel.runtime.states import TASK_TERMINAL_STATES
from finintel.task_stages import task_stage_clause
from finintel.transcription.real_correction import task_id

from .coverage import Coverage
from .transcript_final import FrozenInput


async def may_summarize(
    db: AsyncSession, frozen: FrozenInput, head: DocumentVersion | None
) -> bool:
    coverage = frozen.coverage
    sid, cid = coverage.session_id, coverage.content_id
    info = RecordingRun.process_info
    review = await db.scalar(
        select(info["audio_review_v1"])
        .where(RecordingRun.session_id == sid)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if not isinstance(review, dict):
        return True
    if head and review.get("state") == "FROZEN":
        # 旧报告已冻结。修正录像缺口的读取投影不能触发付费修订。
        return False
    appended = review.get("state") == "APPENDED"
    late = review.get("late_tail_v1") is True
    if not appended and not late:
        return True
    if late and head:
        prior = Coverage.model_validate(head.payload["coverage"])
        # 录像时长、缺口、空识别或提示词变化本身都不是新增正文。
        if (
            prior.session_id != sid
            or prior.content_id != cid
            or not appended
            or len(coverage.lines) != len(prior.lines) + 1
            or coverage.lines[:-1] != prior.lines
            or coverage.lines[-1].end_ms != review.get("audio_end_ms")
        ):
            return False
    if appended and coverage.lines:
        line = coverage.lines[-1]
        if (
            line.end_ms == review.get("audio_end_ms")
            and line.corrected_version_id is None
            and await authorized_session(db, cid, "correction") == sid
        ):
            # ASR 提交和校对建单之间也能收到唤醒。成功后若快照仍是原稿，下一轮重读。
            state = await db.scalar(
                select(Task.state).where(
                    Task.content_id == cid,
                    Task.kind == "live_segment.correct",
                    Task.id == task_id(line.raw_version_id),
                )
            )
            if state == "SUCCESS" or state not in TASK_TERMINAL_STATES:
                return False
    if not late:
        return True
    # 不能用新的输入摘要绕开上一版排空、费用未知或暂停。当前摘要由原检查点续接。
    old = task_stage_clause("live.summary") & (
        Task.input_manifest["semantic_inputs"]["digest"].astext.is_distinct_from(frozen.digest)
    )
    return not await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == cid,
            or_(
                old & (Task.state.not_in(TASK_TERMINAL_STATES) | reconciliation_clause()),
                Task.kind.in_(("live_segment.asr", "live_segment.correct"))
                & reconciliation_clause(),
            ),
        )
        .limit(1)
    )
