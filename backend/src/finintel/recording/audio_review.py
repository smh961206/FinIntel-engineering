"""关场补偿复用现有音频扫描，不在录像器或数据库事务中运行媒体工具。"""

import asyncio
import hashlib
import subprocess
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import (
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingGap,
    RecordingRun,
    Report,
    Task,
)
from finintel.history import visible
from finintel.live_health import reconciliation_clause
from finintel.live_media import seal_audio
from finintel.live_policy import authorized_session
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.task_stages import task_stage_clause
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import enqueue_asr

from .access import VerifiedClip, sealed_bytes, verified_clip
from .archive_audio import Supplement, extract_tail
from .audio_status import spool_confirmed
from .dispatch import _manifest, _read
from .flv_retry import RecordingBusy, eligible, require_idle
from .reclaim_status import recording_protected
from .retirement import lock_retained_run
from .speech import VERSION, speech_edges


def _end(run: RecordingRun) -> int:
    end = run.process_info.get("recovered_video_end_ms", run.process_info.get("last_end_ms"))
    if type(end) is not int or end <= 0:
        raise ValueError("缺少可信的封存终点")
    return end


async def _blocked(db: AsyncSession, live: LiveSession, run: RecordingRun) -> str | None:
    if await db.scalar(
        select(RecordingRun.id)
        .where(RecordingRun.session_id == live.id, RecordingRun.run_no > run.run_no)
        .limit(1)
    ):
        return "SUPERSEDED"
    if (
        run.process_info.get("manual_stop")
        or not run.process_info.get("auto_identity")
        or live.state != "CLOSED"
        or live.platform_state != "OFFLINE"
        or not live.ended_at
        or not await db.scalar(
            select(LiveSession.id).where(LiveSession.id == live.id, visible("live", LiveSession.id))
        )
    ):
        return "FROZEN"
    info = run.process_info
    review = info["audio_review_v1"]
    recovery = info.get("independent_video_recovery")
    after_end = recovery.get("after_end") if isinstance(recovery, dict) else None
    # 只有本版在等待超时后留下的同清单记录可续接。旧 FROZEN 和历史跳过片不追溯。
    if (
        review.get("late_tail_v1") is True
        and review.get("state") == "UNVERIFIED"
        and review.get("reason") == "MISSING_TRACK"
        and review.get("manifest") == info.get("manifest_sha256")
        and not review.get("skipped")
        and review.get("end_ms") == info.get("last_end_ms")
        and type(review.get("audio_end_ms")) is int
        and _end(run) > review["audio_end_ms"]
        and _end(run) > review["end_ms"]
        and isinstance(after_end, dict)
        and type(after_end.get("event_id")) is int
        and after_end["event_id"] > 0
    ):
        if await db.scalar(
            select(Task.id)
            .where(
                Task.content_id == live.content_id,
                Task.kind.in_(
                    ("live_segment.asr", "live_segment.correct", "live.analysis", "live.summary")
                ),
                reconciliation_clause(),
            )
            .limit(1)
        ):
            return "WAIT_RECONCILIATION"
        return None
    if await db.scalar(
        select(Report.id).where(Report.content_id == live.content_id).limit(1)
    ) or await db.scalar(
        select(Task.id)
        .where(Task.content_id == live.content_id, task_stage_clause("live.summary"))
        .limit(1)
    ):
        return "FROZEN"
    return None


async def _owned(db: AsyncSession, run: RecordingRun) -> RecordingRun:
    latest = await lock_retained_run(db, run.id)
    if (
        not latest
        or latest.fence != run.fence
        or latest.session_id != run.session_id
        or not latest.ended_at
        or latest.state != run.state
        or latest.process_info != run.process_info
        or not spool_confirmed(latest.process_info)
    ):
        raise ValueError("录制归属或核验基线变化")
    return latest


async def _finish(runtime: TaskRuntime, run: RecordingRun, state: str, **details: Any) -> None:
    async with runtime.database.session_factory.begin() as db:
        current = await _owned(db, run)
        info = current.process_info
        review = dict(info["audio_review_v1"])
        review.pop("reason", None)
        current.process_info = {
            **info,
            "audio_review_v1": {
                **review,
                "state": state,
                "end_ms": _end(current),
                **details,
            },
        }


async def _registered(db: AsyncSession, artifact: UUID) -> bool:
    return bool(
        await db.scalar(
            select(MediaHold.id)
            .join(Task, Task.id == MediaHold.task_id)
            .where(
                MediaHold.artifact_id == artifact,
                MediaHold.reason == "asr",
                Task.kind == "live_segment.asr",
            )
            .limit(1)
        )
    )


async def _last(db: AsyncSession, run: RecordingRun, track: str) -> MediaSegment | None:
    return await db.scalar(
        select(MediaSegment)
        .where(MediaSegment.run_id == run.id, MediaSegment.track == track)
        .order_by(MediaSegment.sequence_no.desc())
        .limit(1)
    )


async def _blob(db: AsyncSession, segment: MediaSegment, content: UUID) -> MediaBlob:
    row = await db.scalar(
        select(MediaBlob)
        .join(MediaArtifact, MediaArtifact.blob_id == MediaBlob.id)
        .where(
            MediaArtifact.id == segment.artifact_id,
            MediaArtifact.content_id == content,
            MediaArtifact.kind == segment.track,
            MediaArtifact.part_no == 1,
            MediaArtifact.released_at.is_(None),
            MediaBlob.state == "ready",
            MediaBlob.deleted_at.is_(None),
        )
    )
    if not row:
        raise ValueError("补偿来源媒体不可用")
    return row


def _verified(root: Path, blob: MediaBlob) -> bytes:
    name = Path(blob.relative_path)
    if name.is_absolute() or ".." in name.parts or not 0 < blob.size_bytes <= 64 * 1024**2:
        raise ValueError("媒体范围不符")
    raw = sealed_bytes(root / name.parent, name.name, blob.size_bytes)
    if len(raw) != blob.size_bytes or hashlib.sha256(raw).hexdigest() != blob.sha256:
        raise ValueError("媒体摘要不符")
    return raw


async def _previous_video(db: AsyncSession, video: MediaSegment, content: UUID) -> MediaBlob | None:
    prior = await db.scalar(
        select(MediaSegment).where(
            MediaSegment.run_id == video.run_id,
            MediaSegment.track == "video",
            MediaSegment.sequence_no == video.sequence_no - 1,
            MediaSegment.end_ms == video.start_ms,
        )
    )
    return await _blob(db, prior, content) if prior else None


async def preview(
    runtime: TaskRuntime,
    root: Path,
    run: RecordingRun,
    audio: MediaSegment,
    video: MediaBlob,
    previous: MediaBlob | None = None,
) -> Supplement | None:
    loop = asyncio.get_running_loop()

    def check() -> None:
        asyncio.run_coroutine_threadsafe(require_idle(runtime.database), loop).result()

    def extract() -> Supplement | None:
        check()
        folder = root / run.id.hex
        records = _manifest(folder, run, real=True)
        if records[-1][2] > 32 * 1024**2:
            raise ValueError("尾部 TS 超限")
        ts = _read(folder, len(records) - 1, records[-1:])[0]
        check()
        with ExitStack() as locks:

            def open_clip(blob: MediaBlob) -> VerifiedClip:
                check()
                return locks.enter_context(
                    verified_clip(root, blob.relative_path, blob.size_bytes, blob.sha256)
                )

            mkv = open_clip(video)
            return extract_tail(
                run.id,
                audio.sequence_no + 1,
                audio.end_ms,
                _end(run),
                Fraction(audio.source_pts["audio_packet_end"]),
                ts,
                mkv,
                check_idle=check,
                previous=open_clip(previous) if previous else None,
            )

    return await asyncio.to_thread(extract)


async def review_audio(
    runtime: TaskRuntime, providers: ProviderRegistry, root: Path, run: RecordingRun
) -> list[TaskView]:
    """只追加末片。封存和建单之间崩溃时先找已有补充片，禁止再次切片或换配置重呼。"""
    database = runtime.database
    async with database.session() as db:
        live = await db.get(LiveSession, run.session_id)
        if (
            not live
            or not live.ended_at
            or live.state == "FINALIZING"
            or run.process_info.get("deferred_archive")
        ):
            return []
        blocked = await _blocked(db, live, run)
        if blocked == "WAIT_RECONCILIATION":
            return []
        last = await _last(db, run, "audio")
        video = await _last(db, run, "video")
        recoverable = not video and bool(last) and eligible(live, run)
        if not blocked and not video:
            wait = timedelta(minutes=30 if recoverable else 5)
            if datetime.now(UTC) - live.ended_at < wait:
                return []
        if not blocked and last and video:
            if await recording_protected(db):
                return []
            if await authorized_session(db, live.content_id, "asr") != live.id:
                return []
            clip = await _blob(db, video, live.content_id)
            saved = last.source_pts.get("speech", {}).get("archive")
            registered = await _registered(db, last.artifact_id)
            prior_clip = None
            if (saved and saved.get("previous_sha256")) or (
                not saved
                and last.end_ms < video.end_ms
                and video.sequence_no > 0
                and video.start_ms <= last.end_ms
            ):
                prior_clip = await _previous_video(db, video, live.content_id)
            # 从实际 ASR 身份取全场序号，不能按其他运行的文件数推算。
            anchor = last
            if saved:
                previous = await db.scalar(
                    select(MediaSegment).where(
                        MediaSegment.run_id == run.id,
                        MediaSegment.track == "audio",
                        MediaSegment.sequence_no == last.sequence_no - 1,
                    )
                )
                if not previous or previous.end_ms != last.start_ms:
                    raise ValueError("尾片前序已变化")
                anchor = previous
            review = run.process_info["audio_review_v1"]
            if review.get("late_tail_v1") and anchor.end_ms != review.get("audio_end_ms"):
                raise ValueError("迟到录像的原音频边界已变化")
            numbers = set(
                await db.scalars(
                    select(Task.input_manifest["semantic_inputs"]["sequence_no"].as_integer())
                    .join(MediaHold, MediaHold.task_id == Task.id)
                    .where(
                        Task.content_id == live.content_id,
                        Task.kind == "live_segment.asr",
                        MediaHold.reason == "asr",
                        MediaHold.artifact_id == anchor.artifact_id,
                    )
                )
            )
            if len(numbers) != 1:
                raise ValueError("尾片前序转写身份不唯一")
            seq = numbers.pop()
            if type(seq) is not int or seq < 0:
                raise ValueError("尾片前序序号无效")
            if saved:
                wav = await _blob(db, last, live.content_id)
    if blocked or not last or not video:
        await _finish(
            runtime,
            run,
            blocked or "UNVERIFIED",
            reason=blocked or "MISSING_TRACK",
            **({"late_tail_v1": True} if not blocked and recoverable else {}),
        )
        return []
    cid = live.content_id

    async def guard(db: AsyncSession) -> None:
        current = await _owned(db, run)
        session = await db.get(LiveSession, run.session_id)
        if (
            not session
            or session.content_id != cid
            or await _blocked(db, session, current)
            or await authorized_session(db, cid, "asr") != session.id
            or await recording_protected(db)
        ):
            raise RecordingBusy("授权变化或录制中，停止追加")
        head = await _last(db, run, "video")
        if prior_clip:
            prior = await _previous_video(db, video, cid)
            if not prior or prior.id != prior_clip.id or prior.sha256 != prior_clip.sha256:
                raise ValueError("前一片录像已变化")
        if (
            not head
            or head.id != video.id
            or (await _blob(db, head, cid)).sha256 != clip.sha256
            or await db.scalar(
                select(RecordingGap.id)
                .where(
                    RecordingGap.session_id == session.id,
                    RecordingGap.start_ms < segment.end_ms,
                    (RecordingGap.end_ms.is_(None) | (RecordingGap.end_ms > segment.start_ms)),
                )
                .limit(1)
            )
        ):
            raise ValueError("录像已变化或存在无法跨越的缺口")

    if saved:
        if (
            saved["sha256"] != clip.sha256
            or saved.get("previous_sha256") != (prior_clip.sha256 if prior_clip else None)
            or saved["manifest"] != run.process_info["manifest_sha256"]
        ):
            raise ValueError("尾片恢复来源变化")
        artifact = last.artifact_id
        segment = AudioSegment.from_wav(
            await asyncio.to_thread(_verified, root, wav),
            run_id=run.id,
            seq=last.sequence_no,
            start_ms=last.start_ms,
            sample_count=last.source_pts["sample_count"],
        )
    else:
        if not registered:
            raise ValueError("原音频尚未建单")
        if last.end_ms >= video.end_ms:
            await _finish(runtime, run, "CHECKED", audio_end_ms=last.end_ms)
            return []
        if video.end_ms != _end(run) or video.start_ms > last.end_ms:
            await _finish(runtime, run, "UNVERIFIED", reason="NO_COMMON_EDGE")
            return []
        try:
            try:
                tail = await preview(runtime, root, run, last, clip, prior_clip)
            except subprocess.TimeoutExpired:
                # 仅重试无副作用的本地提取。若其他账号开播，保留待核状态。
                await require_idle(database)
                tail = await preview(runtime, root, run, last, clip, prior_clip)
        except subprocess.TimeoutExpired:
            await require_idle(database)
            await _finish(runtime, run, "UNVERIFIED", reason="PROBE_TIMEOUT")
            return []
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            ArithmeticError,
            FileNotFoundError,
            subprocess.CalledProcessError,
        ) as exc:
            await _finish(runtime, run, "UNVERIFIED", reason=type(exc).__name__)
            return []
        if not tail:
            await _finish(runtime, run, "CHECKED", audio_end_ms=last.end_ms)
            return []
        chunk = tail.audio
        async with database.session() as db:
            if await db.scalar(
                select(RecordingGap.id)
                .where(
                    RecordingGap.session_id == live.id,
                    RecordingGap.start_ms < chunk.end_ms,
                    RecordingGap.end_ms.is_(None) | (RecordingGap.end_ms > chunk.start_ms),
                )
                .limit(1)
            ):
                conflict = True
            else:
                conflict = False
        if conflict:
            await _finish(runtime, run, "UNVERIFIED", reason="RECORDING_GAP")
            return []
        segment = AudioSegment.from_wav(
            chunk.wav,
            run_id=run.id,
            seq=chunk.seq,
            start_ms=chunk.start_ms,
            sample_count=chunk.sample_count,
        )
        saved = {
            "sha256": tail.origin,
            **({"previous_sha256": prior_clip.sha256} if prior_clip else {}),
            "offset": tail.offset,
            "packets": tail.packets,
            "manifest": run.process_info["manifest_sha256"],
        }
        plan = {
            "version": VERSION,
            "batch": -1,
            "index": 0,
            "points": [0, chunk.sample_count],
            "onsets": await asyncio.to_thread(speech_edges, chunk.wav[44:]),
            "archive": saved,
        }
        await require_idle(database)
        artifact = await seal_audio(database, root, chunk, speech_plan=plan, review_guard=guard)
        registered = False
    tasks = []
    if not registered:

        async def submit_guard(db: AsyncSession) -> None:
            await guard(db)
            if await _registered(db, artifact) or await db.scalar(
                select(Task.id)
                .where(
                    Task.content_id == cid,
                    Task.kind == "live_segment.asr",
                    Task.input_manifest["semantic_inputs"]["sequence_no"].as_integer() == seq + 1,
                )
                .limit(1)
            ):
                raise ValueError("尾片已有转写记录")

        tasks.append(
            await enqueue_asr(
                runtime,
                providers,
                artifact_id=artifact,
                audio=segment,
                sequence_no=seq + 1,
                review_guard=submit_guard,
            )
        )
    await _finish(runtime, run, "APPENDED", audio_end_ms=segment.end_ms, archive=saved)
    return tasks
