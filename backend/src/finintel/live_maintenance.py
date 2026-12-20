"""Worker 的独立维护循环。每条链路单独分页，不在任务间共享事务。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from finintel.ai.providers import ProviderRegistry
from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.recording.reconcile import reconcile_page
from finintel.recording.recovery import recover_page
from finintel.runtime.service import TaskRuntime
from finintel.timeline import Batch
from finintel.timeline.report_index import index_page
from finintel.timeline.schedule import schedule_page
from finintel.timeline.trigger import scan_revisions
from finintel.transcription.candidates import load_seed
from finintel.transcription.entity import EntitySample, scan_entities
from finintel.transcription.holds import release_terminal_holds
from finintel.transcription.pilot import resolve_correction_live, resolve_next_live
from finintel.transcription.reading_layout_jobs import scan_reading_layouts
from finintel.transcription.real_correction import scan_real_correction
from finintel.transcription.schedule import CorrectionSample, scan_corrections

logger = logging.getLogger(__name__)
type Page = Callable[[UUID | None], Awaitable[UUID | None]]


async def _poll(name: str, scan: Page, *, interval: float = 1) -> None:
    cursor = None
    while True:
        try:
            cursor = await scan(cursor)
        except Exception as exc:
            # 对外仅记录异常类型，避免 SQL 参数、内容或本地路径进入日志。
            logger.warning("直播维护失败 stage=%s error=%s", name, type(exc).__name__)
        await asyncio.sleep(interval)


@asynccontextmanager
async def live_maintenance(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    *,
    samples: tuple[Batch, ...] = (),
    corrections: tuple[CorrectionSample, ...] = (),
    entities: tuple[EntitySample, ...] = (),
    real_asr_sessions: tuple[UUID, ...] = (),
    next_live: ASRNextLive | None = None,
    correction_pilot: CorrectionPilot | None = None,
    reading_layout_pilot: ReadingLayoutPilot | None = None,
    correction_seed_path: Path | None = None,
) -> AsyncIterator[None]:
    """启动和回收独立扫描器。只有显式注入的离线样本可触发校对、实体关联或时间轴修订。"""
    completed_manifests: dict[UUID, str] | None = {} if real_asr_sessions or next_live else None

    async def audio(after: UUID | None) -> UUID | None:
        sessions = real_asr_sessions
        if next_live is not None:
            async with runtime.database.session() as db:
                selected = await resolve_next_live(db, next_live)
            if selected is None:
                return None
            sessions = (selected,)
        return await recover_page(
            runtime,
            providers,
            root,
            after=after,
            real_sessions=sessions,
            completed_manifests=completed_manifests,
        )

    async def holds(after: UUID | None) -> UUID | None:
        _, cursor = await release_terminal_holds(runtime.database, after=after)
        return cursor

    async def revisions(_: UUID | None) -> None:
        await scan_revisions(runtime, samples)

    async def correct(_: UUID | None) -> None:
        await scan_corrections(runtime, corrections)

    async def classify(_: UUID | None) -> None:
        await scan_entities(runtime, entities)

    stages: dict[str, Page] = {
        "recording": lambda after: reconcile_page(runtime.database, root, after=after),
        "audio": audio,
        "holds": holds,
        "index": lambda after: index_page(runtime, after=after),
        "reports": lambda after: schedule_page(runtime, after=after),
    }
    if corrections:
        stages["correction"] = correct
    if correction_pilot is not None and correction_seed_path is not None:
        seed = load_seed(correction_seed_path)

        async def real_correct(after: UUID | None) -> UUID | None:
            if next_live is not None:
                async with runtime.database.session() as db:
                    selected = await resolve_correction_live(db, next_live)
                if selected != correction_pilot.session_id:
                    return None
            return await scan_real_correction(runtime, correction_pilot, seed, after)

        stages["real-correction"] = real_correct
    if reading_layout_pilot is not None:

        async def reading(after: UUID | None) -> UUID | None:
            if next_live is not None:
                async with runtime.database.session() as db:
                    selected = await resolve_correction_live(db, next_live)
                if selected != reading_layout_pilot.session_id:
                    return None
            return await scan_reading_layouts(runtime, reading_layout_pilot, after)

        stages["reading-layout"] = reading
    if entities:
        stages["entities"] = classify
    if samples:
        stages["timeline"] = revisions
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(
                _poll(name, scan, interval=10 if name == "reading-layout" else 1),
                name=f"live-{name}",
            )
            for name, scan in stages.items()
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
