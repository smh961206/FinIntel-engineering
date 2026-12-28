"""仅对已明确对账、无法恢复原始结果的 Fake 识别执行一次人工重调度。"""

import asyncio
import hashlib
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import (
    AgentRun,
    MediaArtifact,
    MediaBlob,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.recording.access import lock_fd
from finintel.runtime.service import TaskRuntime, TaskView

from .checkpoint import KEY
from .persistence import Input, _authority, _fake


def _verify_wav(root: Path, spec: Input) -> str:
    audio = spec.audio
    relative = Path("audio", audio.sha256[:2], audio.sha256 + ".wav")
    path = root / relative
    size = 44 + 2 * audio.sample_count
    if (
        path.is_symlink()
        or not path.is_file()
        or path.resolve() != root.resolve() / relative
        or path.stat().st_size != size
    ):
        raise ValueError("封存音频不可用")
    with path.open("rb") as source:
        lock_fd(source.fileno())
        if hashlib.sha256(source.read(size + 1)).hexdigest() != audio.sha256:
            raise ValueError("音频摘要不符")
    return str(relative)


async def reschedule_asr(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    *,
    task_id: UUID,
    revision: int,
    ledger_id: UUID,
    approve_resend: bool,
) -> TaskView:
    """仅当操作者确认原响应无法恢复且接受再次计费时调用。费用对账独立完成。"""
    if approve_resend is not True:
        raise ValueError("未明确批准重发")
    before = (await runtime.get_task(task_id)).task
    if before.kind != "live_segment.asr" or before.state != "RETRY_WAITING":
        raise ValueError("不是待重试的 ASR")
    spec = Input.model_validate(before.input_manifest["semantic_inputs"])
    relative = await asyncio.to_thread(_verify_wav, root, spec)
    async with runtime.database.session_factory.begin() as db:
        task = await db.get(Task, task_id, with_for_update=True)
        if (
            not task
            or task.kind != "live_segment.asr"
            or task.input_manifest != before.input_manifest
            or task.input_manifest.get("runtime_handler") != "live_asr"
            or task.content_id != spec.content_id
            or _fake(providers)[1] != spec.signature
            or task.state != "RETRY_WAITING"
            or KEY in task.result_manifest
            or task.control != "none"
            or task.revision != revision
            or task.dispatch_generation != before.dispatch_generation
        ):
            raise ValueError("任务、版本或识别配置已变化")
        attempt = await db.scalar(
            select(TaskAttempt)
            .where(TaskAttempt.task_id == task.id)
            .order_by(TaskAttempt.attempt_no.desc())
            .limit(1)
            .with_for_update()
        )
        if (
            not attempt
            or attempt.dispatch_generation != task.dispatch_generation
            or attempt.ended_at is None
        ):
            raise ValueError("最新尝试不符合重发条件")
        recovery = task.result_manifest.get("recovery")
        failed = (
            attempt.state == "FAILED"
            and attempt.fence == task.result_manifest.get("published_by_fence")
            and (attempt.error or {}).get("side_effect_state") == "unknown"
        )
        lost = (
            attempt.state == "LOST"
            and isinstance(recovery, dict)
            and recovery.get("attempt_id") == str(attempt.id)
            and recovery.get("fence") == attempt.fence
            and recovery.get("side_effect_state") == "unknown"
        )
        if not (failed or lost):
            raise ValueError("最新尝试不符合重发条件")
        proof = await db.scalar(
            select(UsageLedger.id)
            .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .where(
                AgentRun.task_attempt_id == attempt.id,
                AgentRun.agent_kind == "asr",
                AgentRun.state == "UNKNOWN_EXTERNAL",
                AgentRun.finished_at.is_not(None),
                AgentRun.input_manifest == spec.model_dump(mode="json"),
                AgentRun.model_snapshot["simulated"].as_boolean().is_(True),
                UsageReservation.state == "settled",
                UsageLedger.id == ledger_id,
                UsageLedger.provider == "fake",
                UsageLedger.quality == "reconciled",
                UsageLedger.usage["simulated"].as_boolean().is_(True),
                UsageLedger.usage["real_supplier_spend"].as_boolean().is_(False),
            )
        )
        if not proof or await runtime.reconciliation_required(db, task):
            raise ValueError("缺少本次尝试的明确对账凭据")
        artifact = await db.scalar(
            select(MediaArtifact.id)
            .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
            .where(MediaArtifact.id == spec.artifact_id, MediaBlob.relative_path == relative)
            .with_for_update()
        )
        if not artifact:
            raise ValueError("封存路径不符")
        await _authority(db, spec, task.id)
        task.result_manifest = {**task.result_manifest, "asr_resend_ledger_id": str(ledger_id)}
        task.revision += 1
        await runtime._queue_task_locked(db, task, reason="asr_resend_confirmed")
        return TaskView(task=task, attempt_no=attempt.attempt_no)
