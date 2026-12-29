"""合成流及常态录制异常退出对账。仅确认数据库已登记摘要的前缀和最终清单。"""

import asyncio
import csv
import hashlib
import json
import logging
import subprocess
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import (
    AuditLog,
    Creator,
    DomainEvent,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .access import media_directory
from .audio_status import spool_confirmed
from .input_journal import InputEvidence, materialize_checkpoint
from .input_recovery import recover_input
from .lease import LeaseConflict, Ticket, Video, _register_video, register_capture
from .media_discontinuity import MEDIA_DISCONTINUITY, media_gap_evidence
from .packet_edges import edges
from .retirement import recording_is_retired
from .retry import RECOVERABLE_CAPTURE_FAILURES
from .rolling import (
    RollingIndex,
    StoragePressure,
    live_rolling_policy,
    sealed_digest,
    spool_bounds,
    spool_gaps,
)
from .supervisor import DamagedFinalVideo, claim_existing, original_lock_scope, verify_closed_videos
from .tail import Tail, verify_tail

logger = logging.getLogger(__name__)

MAX_TAIL_VIDEO_BYTES = 512 * 1024**2


def verify_prefix(
    root: Path, run: RecordingRun, *, check_idle: Callable[[], None] | None = None
) -> str:
    """在同一录制锁内复核快照。未提交的磁盘文件绝不参与计算恢复位置。"""
    info = run.process_info
    batches = info.get("audio_batches")
    if batches is None:
        if any(key in info for key in ("manifest", "manifest_sha256", "last_end_ms")):
            raise ValueError("封存元数据不全")
        return "FAILED"
    if (
        type(batches) is not int
        or batches <= 0
        or (
            run.state not in ("RECORDING", "INTERRUPTED", "STOPPING")
            and not (run.state == "STOPPED" and info.get("deferred_archive"))
        )
    ):
        raise ValueError("封存批次不符")
    folder = root / run.id.hex
    filename = f"rolling-{batches:06d}.json"
    path = folder / filename
    if (
        info.get("manifest") != filename
        or folder.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise ValueError("封存清单不可用")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != info["manifest_sha256"]:
        raise ValueError("清单摘要不符")
    data = json.loads(raw)
    if (data["session"], data["run"], data["fence"]) != (
        str(run.session_id),
        str(run.id),
        run.fence,
    ):
        raise ValueError("清单归属不符")
    records = data["segments"]
    if len(records) != 5 * batches:
        raise ValueError("封存片数不符")
    if spool_gaps(records, info["start_ms"]) != data.get("spool_gaps", []):
        raise ValueError("滚动 TS 缺口不匹配")
    for i, (piece, digest) in enumerate(zip(records, data["spool_sha256"], strict=True)):
        if check_idle and i % 5 == 0:
            check_idle()
        name, start, end, size = piece
        if (
            name != f"spool-{i:06d}.ts"
            or type(start) is not int
            or type(end) is not int
            or start < 0
            or end <= start
        ):
            raise ValueError("封存片偏移不符")
        if sealed_digest(folder / name) != digest or (folder / name).stat().st_size != size:
            raise ValueError("封存片摘要或长度不符")
    if records[-1][2] != info["last_end_ms"]:
        raise ValueError("封存终点不符")
    return "INTERRUPTED"


async def _finish(
    database: Database, creator: UUID, snapshot: RecordingRun, terminal: str, tail: Tail
) -> None:
    async with database.session() as db, db.begin():
        lease = await db.scalar(
            select(RecordingLease)
            .where(
                RecordingLease.session_id == snapshot.session_id,
                RecordingLease.creator_id == creator,
            )
            .with_for_update()
        )
        run = await db.get(RecordingRun, snapshot.id, with_for_update=True)
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        if (
            not lease
            or lease.expires_at > now
            or lease.session_id != snapshot.session_id
            or lease.owner_id != str(snapshot.id)
            or lease.fence != snapshot.fence
            or not run
            or run.ended_at is not None
            or run.run_no != snapshot.run_no
            or run.state != snapshot.state
            or run.session_id != snapshot.session_id
            or run.fence != snapshot.fence
            or run.process_info != snapshot.process_info
        ):
            raise LeaseConflict("对账期间租约或批次已变化")
        if tail.videos:
            if await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == run.session_id, RecordingRun.run_no > run.run_no
                )
            ):
                raise LeaseConflict("已有后续录制")
            ticket = Ticket(creator, run.session_id, run.id, run.run_no, run.fence)
            await register_capture(db, ticket, tail.videos, tail.gaps, now)
        run.state = "RECONNECT_WAIT" if tail.final else terminal
        run.ended_at = now
        info = dict(run.process_info)
        info.pop("pending_final_sha256", None)
        run.process_info = {
            **info,
            **tail.final,
            "reconciled": True,
            "tail_unverified": not tail.final,
            "recovered_videos": len(tail.videos),
            "gaps": tail.gaps,
        }


async def reconcile_page(
    database: Database, root: Path, *, after: UUID | None = None, limit: int = 8
) -> UUID | None:
    """分页扫描过期合成租约。上一页返回游标，末页返回 None。"""
    if not 1 <= limit <= 100:
        raise ValueError("对账批量无效")
    query = (
        select(RecordingRun, LiveSession)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .join(RecordingLease, RecordingLease.session_id == LiveSession.id)
        .where(
            RecordingLease.expires_at <= func.clock_timestamp(),
            RecordingLease.session_id == RecordingRun.session_id,
            RecordingLease.fence == RecordingRun.fence,
            RecordingRun.ended_at.is_(None),
            RecordingRun.state.in_(("STARTING", "RECORDING")),
            RecordingRun.process_info["synthetic"].as_boolean().is_(True),
        )
        .order_by(RecordingRun.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(RecordingRun.id > after)
    async with database.session() as db:
        page = (await db.execute(query)).all()
    for run, live in page:
        try:
            with claim_existing(
                root, original_lock_scope(live, run), account_scope=live.account_id
            ) as (_, lock_id):
                if (
                    lock_id != run.process_info["lock_id"]
                    or run.process_info.get("synthetic") is not True
                ):
                    raise LeaseConflict("锁或运行类型不符")
                folder = root / run.id.hex
                with media_directory(folder) if folder.exists() else nullcontext():
                    terminal = await asyncio.to_thread(verify_prefix, root, run)
                    tail = await asyncio.to_thread(verify_tail, root, run)
                    await _finish(database, live.creator_id, run, terminal, tail)
        except (
            LeaseConflict,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            StoragePressure,
            subprocess.SubprocessError,
        ) as exc:
            logger.warning("录制待对账 run=%s error=%s", run.id, type(exc).__name__)
    return page[-1][0].id if len(page) == limit else None


def recoverable_tail_videos(
    root: Path, run: RecordingRun, tail: Tail
) -> tuple[tuple[Video, ...], list[dict[str, object]]]:
    """核验 SpoolTimelineError 后 FFmpeg 已关闭但尚未提交的完整 MKV 尾片。

    TS 尾片可能因上游结束只剩少量包，不能拿它推算时长；完整 MKV 则独立核对
    已关闭 CSV、首尾包时间、前后相邻边界、文件摘要和 FFmpeg 双轨解码。任何一项
    不满足都保留原样为未核验尾片，不猜测追加。
    """
    info = run.process_info
    if (
        run.state != "INTERRUPTED"
        or not run.ended_at
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("manual_stop")
        or info.get("tail_unverified") is not True
        or info.get("recoverable_failure") != "SpoolTimelineError"
        or info.get("pending_final_sha256")
        or info.get("video_backfill")
        or not tail.videos
        or tail.final
    ):
        return tail.videos, []
    folder = root / run.id.hex
    csv_path = folder / "video.csv"
    if (
        folder.is_symlink()
        or csv_path.is_symlink()
        or not csv_path.is_file()
        or not csv_path.read_bytes().endswith(b"\n")
        or csv_path.stat().st_size > 4 * 1024**2
    ):
        return tail.videos, []
    rows = list(csv.reader(csv_path.read_text().splitlines()))
    if len(rows) < len(tail.videos):
        return tail.videos, []
    origin = info["start_ms"]
    videos = list(tail.videos)
    added: list[Video] = []
    gaps: list[dict[str, object]] = []
    for i, row in enumerate(rows):
        name = f"video-{i:06d}.mkv"
        if len(row) != 3 or row[0] != name:
            raise ValueError("尾片 CSV 与原片不一致")
        try:
            start, end = Decimal(row[1]), Decimal(row[2])
        except ArithmeticError:
            raise ValueError("尾片 CSV 时间无效") from None
        if not start.is_finite() or not end.is_finite() or end <= start:
            raise ValueError("尾片 CSV 时间无效")
        start_ms, end_ms = origin + round(start * 1000), origin + round(end * 1000)
        path = folder / name
        if (
            path.is_symlink()
            or not path.is_file()
            or not 0 < path.stat().st_size <= MAX_TAIL_VIDEO_BYTES
        ):
            raise ValueError("尾片文件不可核验")
        digest = sealed_digest(path)
        size = path.stat().st_size
        if i < len(tail.videos):
            previous = tail.videos[i]
            if (
                previous.name != name
                or previous.digest != digest
                or previous.size != size
                or previous.end_ms != end_ms
                or abs(previous.start_ms - start_ms) > 5
            ):
                raise ValueError("已登记前缀发生变化")
            continue
        prior = videos[-1]
        track = edges(path)["video"]
        if (
            abs(track.first + origin - start_ms) > 1
            or abs(track.last + track.duration + origin - end_ms) > 5
        ):
            raise ValueError("尾片包时间与 CSV 不符")
        left, right = spool_bounds(
            row[1],
            row[2],
            origin,
            prior.end_ms,
            allow_gap=True,
            adjacent=(folder / prior.name, path),
        )
        left = max(start_ms, left)
        if right <= left or left < prior.end_ms:
            raise ValueError("尾片与已登记前缀冲突")
        if left > prior.end_ms:
            gaps.append(
                {
                    "start_ms": prior.end_ms,
                    "end_ms": left,
                    "reason": "MEDIA_GAP",
                    "precision": "PTS",
                }
            )
        # 与显式补登使用同一条回放派生与 FFmpeg 双轨解码门禁。
        from .archive_check import check_clip

        check_clip(
            root,
            MediaBlob(
                relative_path=f"{run.id.hex}/{name}",
                sha256=digest,
                size_bytes=size,
                mime_type="video/x-matroska",
            ),
            start_ms - origin,
        )
        video = Video(name, digest, size, left, right)
        videos.append(video)
        added.append(video)
    if not added:
        # 换线后的最后 TS 已关闭但 FFmpeg 尚未写出下一条最终 MKV 时，
        # 从已核验视频前缀后的完整 TS 重封装独立尾片，绝不覆盖活动 MKV。
        from .spool_recovery import recover_closed_ts_tail

        tail_video = recover_closed_ts_tail(root, run, tuple(videos))
        if tail_video is not None:
            prior = videos[-1]
            if tail_video.start_ms > prior.end_ms:
                gaps.append(
                    {
                        "start_ms": prior.end_ms,
                        "end_ms": tail_video.start_ms,
                        "reason": "MEDIA_GAP",
                        "precision": "PTS",
                    }
                )
            videos.append(tail_video)
            added.append(tail_video)
    return tuple(videos), gaps


def _same_recovery_evidence(snapshot: RecordingRun, current: RecordingRun) -> bool:
    """视频核验期间，只允许已结束运行首次确认同一份清单的音频派发。"""
    before, after = snapshot.process_info, current.process_info
    if before == after:
        return True
    if (
        snapshot.state != "INTERRUPTED"
        or snapshot.ended_at is None
        or "audio_dispatch_complete" in before
        or "audio_dispatch_sha256" in before
        or not spool_confirmed(after)
    ):
        return False
    # 发布时从锁内最新值合并，不能抹掉 Worker 刚写入的完成标记。
    expected = dict(before)
    if "audio_review_v1" in after and "audio_review_v1" not in before:
        review = after["audio_review_v1"]
        if (
            not isinstance(review, dict)
            or type(review.get("audio_end_ms")) is not int
            or review
            != {
                "state": "PENDING",
                "end_ms": before.get("recovered_video_end_ms", before.get("last_end_ms")),
                "manifest": before.get("manifest_sha256"),
                "audio_end_ms": review["audio_end_ms"],
                "skipped": before.get("audio_unverified_batches", []),
            }
        ):
            return False
        expected["audio_review_v1"] = review
    return after == {
        **expected,
        "audio_dispatch_complete": True,
        "audio_dispatch_sha256": before.get("manifest_sha256"),
    }


async def recover_real_prefix(
    database: Database,
    root: Path,
    session_id: UUID,
    run_id: UUID,
    *,
    expired: bool = False,
    idle_retry: bool = False,
    reviewed_spool: str | None = None,
    reviewed_raw_tail: bool = False,
    expected_closed_videos: tuple[tuple[Video, ...], str] | None = None,
) -> None:
    """持原博主锁复核。指定关场独立核验结果时，必须整批一致，禁止退回只登记前缀。"""
    async with database.session() as db:
        live = await db.get(LiveSession, session_id)
        snapshot = await db.get(RecordingRun, run_id)
        if not live or not snapshot or snapshot.session_id != session_id:
            raise LeaseConflict("恢复场次与运行不匹配")
        if snapshot.ended_at and await recording_is_retired(db, run_id):
            raise LeaseConflict("已删除的录制不能恢复前缀")
        if expected_closed_videos is not None and (
            expired
            or reviewed_spool is not None
            or reviewed_raw_tail
            or live.state != "CLOSED"
            or live.platform_state != "OFFLINE"
            or not live.ended_at
            or not expected_closed_videos[0]
        ):
            raise LeaseConflict("整批录像复核仅适用于正常关场后的独立补登记")
        creator_id = live.creator_id
        account_id = live.account_id
        scope = original_lock_scope(live, snapshot)
    if idle_retry:
        from .flv_retry import RecordingBusy, RecoveryEvidenceChanged, eligible, require_idle

        if (
            expired
            or reviewed_spool is not None
            or reviewed_raw_tail
            or expected_closed_videos
            or not eligible(live, snapshot)
        ):
            raise LeaseConflict("非关场 FLV 独立重试")
        await require_idle(database)
        loop = asyncio.get_running_loop()

        def check_idle() -> None:
            asyncio.run_coroutine_threadsafe(require_idle(database), loop).result()

    with (
        claim_existing(root, scope, account_scope=account_id) as (fd, lock_id),
        media_directory(root / run_id.hex) if (root / run_id.hex).exists() else nullcontext(),
    ):
        async with database.session() as db:
            lease = await db.scalar(
                select(RecordingLease).where(RecordingLease.account_id == account_id)
            )
            now = await db.scalar(select(func.clock_timestamp()))
            if (
                not lease
                or not now
                or lease.expires_at > now
                or lease.owner_id != str(run_id)
                or lease.fence != snapshot.fence
            ):
                raise LeaseConflict("录制租约未释放或代次已更新")
        if (
            snapshot.process_info.get("synthetic") is not False
            or snapshot.process_info.get("continuous") is not True
            or snapshot.process_info.get("lock_id") != lock_id
        ):
            raise LeaseConflict("真实录制恢复条件不符")
        if expired:
            if (
                snapshot.ended_at
                or snapshot.state not in ("STARTING", "RECORDING", "STOPPING")
                or not snapshot.process_info.get("auto_identity")
            ):
                raise LeaseConflict("不是待恢复的常态录制")
        elif (
            snapshot.state != "INTERRUPTED"
            or not snapshot.ended_at
            or snapshot.process_info.get("manual_stop")
        ):
            raise LeaseConflict("非异常结束的录制")
        if idle_retry:
            await asyncio.to_thread(verify_prefix, root, snapshot, check_idle=check_idle)
            tail = await asyncio.to_thread(verify_tail, root, snapshot, check_idle=check_idle)
        else:
            await asyncio.to_thread(verify_prefix, root, snapshot)
            tail = await asyncio.to_thread(verify_tail, root, snapshot)
        if reviewed_raw_tail:
            info = snapshot.process_info
            if (
                expired
                or reviewed_spool is not None
                or live.state != "CLOSED"
                or live.platform_state != "OFFLINE"
                or not live.ended_at
                or not info.get("input_capture")
                or not info.get("tail_unverified")
                or tail.final
                or not tail.videos
                or [asdict(video) for video in tail.videos] != info.get("sealed_videos")
                or info.get("recovered_video_end_ms") != tail.videos[-1].end_ms
                or any(
                    info.get(key)
                    for key in (
                        "raw_recovery",
                        "video_tail_recovery",
                        "video_backfill",
                        "ts_recovery",
                        "independent_video_recovery",
                    )
                )
            ):
                raise LeaseConflict("非待补登记的已关闭原始录像尾段")
        extra_count = 0
        prefix_only: dict[str, object] | None = None
        independent: dict[str, object] | None = None
        raw_recovery: dict[str, object] | None = None
        # 同一份 FLV 在最终重放时已被确定性解析器拒绝。优先独立解码已关闭的
        # MKV，避免再走一次相同的全量派生而错过收尾。不得放宽原件和前缀核验。
        failed_flv = (
            snapshot.process_info.get("stop_error_stage") == "FINALIZE"
            and snapshot.process_info.get("stop_error_type") == "FlvContinuityError"
            and snapshot.process_info.get("input_protocol") == "FLV"
            and bool(snapshot.process_info.get("input_capture"))
            and not reviewed_raw_tail
        )
        if (
            not failed_flv
            and reviewed_spool is None
            and not tail.final
            and (
                snapshot.process_info.get("input_capture")
                or snapshot.process_info.get("input_checkpoint")
            )
            and (reviewed_raw_tail or not snapshot.process_info.get("recovered_video_end_ms"))
        ):
            try:
                from .session import Session

                origin = snapshot.process_info["start_ms"]
                ticket = Ticket(
                    creator_id, session_id, run_id, snapshot.run_no, snapshot.fence, True
                )
                folder = root / run_id.hex
                policy = live_rolling_policy(root)
                if snapshot.process_info.get("input_capture"):
                    evidence = InputEvidence.from_metadata(snapshot.process_info["input_capture"])
                else:
                    evidence = await asyncio.to_thread(
                        materialize_checkpoint,
                        folder,
                        run=str(run_id),
                        session=str(session_id),
                        fence=snapshot.fence,
                        checkpoint=snapshot.process_info["input_checkpoint"],
                        reserve_bytes=policy.reserve_bytes,
                    )
                index = RollingIndex(folder, ticket, origin)
                index.closed_videos = list(tail.videos)
                session = Session(
                    session_id,
                    snapshot.started_at,
                    run_no=snapshot.run_no,
                    recorder="STARTING",
                    last_end_ms=snapshot.process_info.get("previous_end_ms"),
                    gap_reason=snapshot.process_info.get("gap_reason"),
                    gap_precision=snapshot.process_info.get("gap_precision"),
                )
                captured, videos, manifest = await asyncio.to_thread(
                    recover_input,
                    folder,
                    ticket,
                    session,
                    origin,
                    index,
                    evidence,
                    policy,
                    (fd,),
                )
                marker = manifest["raw_recovery"]
                assert isinstance(marker, dict)
                raw_recovery = marker
                if reviewed_raw_tail:
                    extra_count = len(videos) - len(tail.videos)
                    elapsed = snapshot.process_info.get("input_elapsed_ms")
                    if (
                        extra_count <= 0
                        or type(elapsed) is not int
                        or videos[-1].end_ms < origin + elapsed - 1000
                    ):
                        raise ValueError("原始输入尾段覆盖核验不足")
                tail = Tail(videos, [asdict(gap) for gap in captured.gaps], {})
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                StoragePressure,
                subprocess.SubprocessError,
            ) as exc:
                if reviewed_raw_tail:
                    raise
                logger.warning("原始输入待复核 run=%s error=%s", run_id, type(exc).__name__)
        if (
            reviewed_spool is None
            and not tail.final
            and raw_recovery is None
            and (failed_flv or snapshot.process_info.get("media_validation_state") == "PENDING")
            and not snapshot.process_info.get("recovered_video_end_ms")
        ):
            try:
                from .session import Session

                origin = snapshot.process_info["start_ms"]
                if idle_retry:
                    videos, csv_digest = await asyncio.to_thread(
                        verify_closed_videos,
                        root / run_id.hex,
                        origin,
                        check_idle=check_idle,
                        published_prefix=tail.videos,
                    )
                else:
                    videos, csv_digest = await asyncio.to_thread(
                        verify_closed_videos, root / run_id.hex, origin
                    )
                if videos[: len(tail.videos)] != tail.videos:
                    raise ValueError("独立核验与已公布录像冲突")
                session = Session(
                    session_id,
                    snapshot.started_at,
                    run_no=snapshot.run_no,
                    recorder="STARTING",
                    last_end_ms=snapshot.process_info.get("previous_end_ms"),
                    gap_reason=snapshot.process_info.get("gap_reason"),
                    gap_precision=snapshot.process_info.get("gap_precision"),
                )
                gaps = []
                for video in videos:
                    session, gap = session.media(
                        snapshot.run_no, video.start_ms, video.end_ms, precision="PTS"
                    )
                    if gap:
                        gaps.append(asdict(gap))
                independent = {"csv_sha256": csv_digest, "videos": [asdict(v) for v in videos]}
                tail = Tail(videos, gaps, {})
            except DamagedFinalVideo as exc:
                if not idle_retry or not tail.videos:
                    raise
                prefix_only = {
                    "csv_sha256": exc.csv_digest,
                    "excluded_tail_sha256": exc.tail_digest,
                    "count": len(tail.videos),
                    "end_ms": tail.videos[-1].end_ms,
                }
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                subprocess.SubprocessError,
            ) as exc:
                if idle_retry and isinstance(
                    exc, (TimeoutError, subprocess.TimeoutExpired, BlockingIOError)
                ):
                    raise
                logger.warning("独立录像待复核 run=%s error=%s", run_id, type(exc).__name__)
        if idle_retry:
            if not independent and not prefix_only:
                raise LeaseConflict("独立重试不能只登记未核验的录像前缀")
            await require_idle(database)
        if expected_closed_videos is not None:
            # 预检只约束核验结果，不能跳过锁内重读、解码和摘要校验。
            proof = independent or snapshot.process_info.get("independent_video_recovery")
            if not proof or (tail.videos, proof.get("csv_sha256")) != expected_closed_videos:
                raise LeaseConflict("整批录像与关场预检不符，未登记前缀")
        if (
            raw_recovery is None
            and independent is None
            and not prefix_only
            and tail.videos
            and not tail.final
        ):
            try:
                videos, extra_gaps = await asyncio.to_thread(
                    recoverable_tail_videos, root, snapshot, tail
                )
            except Exception as exc:
                logger.warning("完整尾片待复核 run=%s error=%s", snapshot.id, type(exc).__name__)
            else:
                extra_count = len(videos) - len(tail.videos)
                if extra_count:
                    tail = Tail(videos, [*tail.gaps, *extra_gaps], tail.final)
        spool_evidence: dict[str, object] | None = None
        if reviewed_spool is not None:
            from .spool_recovery import recover_spool

            if expired or tail.videos or tail.final:
                raise LeaseConflict("不是待核验的首段中断")
            video = await asyncio.to_thread(recover_spool, root, snapshot, reviewed_spool)
            tail = Tail((video,), [], {})
            spool_evidence = {"sha256": reviewed_spool, "video": asdict(video)}
        elif (
            not tail.videos
            and not tail.final
            and (
                expired
                or snapshot.process_info.get("stop_reason") == "STORAGE"
                or snapshot.process_info.get("recoverable_failure") in RECOVERABLE_CAPTURE_FAILURES
            )
        ):
            from .spool_recovery import recover_published_spool

            restored = await asyncio.to_thread(recover_published_spool, root, snapshot)
            if restored:
                video, digest = restored
                # 续录首段也须登记上一运行的真实缺口。
                from .session import Session

                session = Session(
                    snapshot.session_id,
                    snapshot.started_at,
                    run_no=snapshot.run_no,
                    recorder="STARTING",
                    last_end_ms=snapshot.process_info.get("previous_end_ms"),
                    gap_reason=snapshot.process_info.get("gap_reason"),
                    gap_precision=snapshot.process_info.get("gap_precision"),
                )
                _, gap = session.media(
                    snapshot.run_no, video.start_ms, video.end_ms, precision="PTS"
                )
                tail = Tail((video,), [asdict(gap)] if gap else [], {})
                spool_evidence = {"sha256": digest, "video": asdict(video), "automatic": True}
        if not expired and (not tail.videos or tail.final):
            raise LeaseConflict("缺少已核验滚动录像前缀")
        gap_evidence: dict[str, object] = {}
        if tail.videos:
            media_gaps = await asyncio.to_thread(
                media_gap_evidence,
                root / run_id.hex,
                tail.videos,
                snapshot.process_info["start_ms"],
                gap_evidence,
                check_idle=check_idle if idle_retry else None,
            )
            if gap_evidence.get("media_gap_validation") == "VERIFIED":
                tail = Tail(
                    tail.videos,
                    [
                        *(g for g in tail.gaps if g["reason"] != MEDIA_DISCONTINUITY),
                        *(asdict(g) for g in media_gaps),
                    ],
                    tail.final,
                )
        async with database.session() as db, db.begin():
            if idle_retry:
                from .reclaim_status import recording_protected

                if await recording_protected(db):
                    raise RecordingBusy("其他录制已启动，暂停关场恢复")
            await db.get(Creator, creator_id, with_for_update=True)
            current = await db.get(LiveSession, session_id, with_for_update=True)
            if snapshot.ended_at and await recording_is_retired(db, run_id):
                raise LeaseConflict("复核期间已删除录制，不能登记恢复结果")
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.account_id == account_id)
                .with_for_update()
            )
            run = await db.get(RecordingRun, run_id, with_for_update=True)
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if (
                not current
                or (
                    (expected_closed_videos is not None or idle_retry)
                    and (
                        current.state != "CLOSED"
                        or current.platform_state != "OFFLINE"
                        or current.ended_at != live.ended_at
                    )
                )
                or not run
                or not lease
                or lease.expires_at > now
                or lease.session_id != session_id
                or lease.fence != snapshot.fence
                or lease.owner_id != str(run_id)
                or run.session_id != session_id
                or run.fence != snapshot.fence
                or run.run_no != snapshot.run_no
                or run.state != snapshot.state
                or run.ended_at != snapshot.ended_at
                or await db.scalar(
                    select(RecordingRun.id)
                    .where(
                        RecordingRun.session_id == session_id, RecordingRun.run_no > snapshot.run_no
                    )
                    .limit(1)
                )
            ):
                raise LeaseConflict("恢复期间运行或租约发生变化")
            if not _same_recovery_evidence(snapshot, run):
                if idle_retry:
                    raise RecoveryEvidenceChanged("复核期间运行证据已更新")
                raise LeaseConflict("恢复期间运行或租约发生变化")
            if (
                tail.videos
                and run.process_info.get("recovered_video_end_ms") == tail.videos[-1].end_ms
            ):
                return
            ticket = Ticket(creator_id, session_id, run_id, run.run_no, run.fence, True)
            # 录制期间音频已独立登记，序号从零开始。只有视频轨可与 MKV 前缀比对。
            registered = (
                await db.execute(
                    select(MediaSegment, MediaBlob)
                    .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
                    .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
                    .where(MediaSegment.run_id == run_id, MediaSegment.track == "video")
                    .order_by(MediaSegment.sequence_no)
                )
            ).all()
            base_count = len(tail.videos) - extra_count
            if registered:
                if not extra_count or len(registered) != base_count:
                    raise LeaseConflict("已有未对账的录像登记")
                for i, ((segment, blob), video) in enumerate(
                    zip(registered, tail.videos[:base_count], strict=True)
                ):
                    if (
                        segment.sequence_no != i
                        or segment.start_ms != video.start_ms
                        or segment.end_ms != video.end_ms
                        or blob.sha256 != video.digest
                        or blob.size_bytes != video.size
                        or blob.relative_path != f"{run.id.hex}/{video.name}"
                    ):
                        raise LeaseConflict("已登记录像与核验前缀冲突")
                await _register_video(db, ticket, tail.videos, now, registered=base_count)
                for gap_info in tail.gaps:
                    existing_gap = await db.scalar(
                        select(RecordingGap.id).where(
                            RecordingGap.session_id == session_id,
                            RecordingGap.start_ms == gap_info["start_ms"],
                            RecordingGap.end_ms == gap_info["end_ms"],
                        )
                    )
                    if not existing_gap:
                        db.add(RecordingGap(session_id=session_id, **gap_info))
            elif tail.videos:
                await register_capture(
                    db, ticket, tail.videos, tail.gaps, now, from_spool=spool_evidence is not None
                )
            info = dict(run.process_info)
            if gap_evidence:
                info["media_gap_validation"] = gap_evidence["media_gap_validation"]
                info["media_gaps"] = gap_evidence.get("media_gaps", [])
                info["audio_joins"] = gap_evidence.get("audio_joins", [])
            if registered and extra_count:
                ended_exists = await db.scalar(
                    select(DomainEvent.event_id)
                    .where(
                        DomainEvent.topic == EventTopic.LIVE_ENDED.value,
                        DomainEvent.object_id == session_id,
                    )
                    .limit(1)
                )
                info["video_tail_recovery"] = {
                    "original_end_ms": tail.videos[base_count - 1].end_ms,
                    "end_ms": tail.videos[-1].end_ms,
                    "run": str(run_id),
                    "added": extra_count,
                    "after_live_end": ended_exists is not None,
                    "videos": [asdict(video) for video in tail.videos[base_count:]],
                }
                if ended_exists is not None:
                    db.add(
                        AuditLog(
                            actor="collector",
                            operation="recording.video_tail_recovery",
                            object_id=session_id,
                            changes={
                                "runs": [
                                    {
                                        "run": str(run_id),
                                        "original_end_ms": tail.videos[base_count - 1].end_ms,
                                        "end_ms": tail.videos[-1].end_ms,
                                        "added": extra_count,
                                    }
                                ]
                            },
                        )
                    )
            if reviewed_spool is not None and (
                current.state != "ACTIVE" or current.platform_state != "LIVE" or current.ended_at
            ):
                raise LeaseConflict("仅允许复核本场直播中断")
            if spool_evidence:
                info["ts_recovery"] = spool_evidence
            if independent is not None or prefix_only is not None:
                info["media_validation_state"] = "PARTIAL"
            if raw_recovery is not None:
                info["raw_recovery"] = raw_recovery
                info["input_capture"] = raw_recovery["input"]
                info["media_validation_state"] = "PARTIAL"
                db.add(
                    AuditLog(
                        actor="collector",
                        operation="recording.raw_input_recovery",
                        object_id=session_id,
                        changes={"run": str(run_id), **raw_recovery},
                    )
                )
            if expired:
                run.ended_at = now
                run.state = (
                    "STOPPED" if tail.final else ("INTERRUPTED" if tail.videos else "FAILED")
                )
                info["orphaned_at"] = lease.heartbeat_at.isoformat()
                info.setdefault("stop_reason", "FAILURE")
                if run.run_no == 1 and info.get("auto_identity"):
                    info.setdefault("reconnect_attempt", 0)
                if tail.final:
                    info.pop("pending_final_sha256", None)
                    info.pop("sealed_videos", None)
            if tail.videos and not tail.final:
                info["recovered_video_end_ms"] = tail.videos[-1].end_ms
            run.process_info = {
                **info,
                **tail.final,
                "recovered_videos": len(tail.videos),
                "tail_unverified": not tail.final,
                "gaps": tail.gaps,
            }
            if extra_count and current.state == "CLOSED":
                from finintel.collection.live_sessions import notify_session

                await db.flush()
                await notify_session(db, current, now, control=True)
                return
            version = await db.get(
                ResourceRevision, ("live_session", str(session_id)), with_for_update=True
            )
            if version:
                version.revision += 1
                version.updated_at = now
            added_ms = sum(v.end_ms - v.start_ms for v in tail.videos)
            recorded_ms = added_ms
            if (independent is not None or prefix_only is not None) and current.state == "CLOSED":
                # 本运行首次登记，增量是整批录像。更正事件仍投影全场实录时长。
                await db.flush()
                recorded_ms = (
                    await db.scalar(
                        select(func.sum(MediaSegment.end_ms - MediaSegment.start_ms))
                        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
                        .where(RecordingRun.session_id == session_id, MediaSegment.track == "video")
                    )
                    or 0
                )
            event = await DomainEventWriter().append(
                db,
                topic=EventTopic.LIVE_RECORDING_UPDATED,
                object_id=session_id,
                payload={
                    "session_id": session_id,
                    "recording_state": run.state,
                    "session_state": current.state,
                    "recorded_ms": recorded_ms,
                },
            )
            if prefix_only is not None:
                # 不签发整批恢复证据，保留原始尾段人工复核和续补入口。
                prefix_only["after_end"] = {"event_id": event.event_id, "added_ms": added_ms}
                run.process_info = {**run.process_info, "verified_prefix_recovery": prefix_only}
                db.add(
                    AuditLog(
                        actor="collector",
                        operation="recording.verified_prefix_recovery",
                        object_id=session_id,
                        changes={"run": str(run_id), **prefix_only},
                    )
                )
            if independent is not None:
                if current.state == "CLOSED":
                    independent["after_end"] = {"event_id": event.event_id, "added_ms": added_ms}
                run.process_info = {**run.process_info, "independent_video_recovery": independent}
                db.add(
                    AuditLog(
                        actor="collector",
                        operation="recording.independent_video_recovery",
                        object_id=session_id,
                        changes={"run": str(run_id), **independent},
                    )
                )


async def reconcile_expired(database: Database, root: Path) -> None:
    """在轮询之外对账，即使已下播也不能让过期运行阻塞关场。"""
    async with database.session() as db:
        candidates = (
            await db.execute(
                select(RecordingRun.session_id, RecordingRun.id)
                .join(RecordingLease, RecordingLease.session_id == RecordingRun.session_id)
                .where(
                    RecordingLease.expires_at <= func.clock_timestamp(),
                    RecordingLease.fence == RecordingRun.fence,
                    RecordingRun.ended_at.is_(None),
                    RecordingRun.state.in_(("STARTING", "RECORDING", "STOPPING")),
                    RecordingRun.process_info["auto_identity"].astext.is_not(None),
                )
            )
        ).all()
    for session_id, run_id in candidates:
        try:
            await recover_real_prefix(database, root, session_id, run_id, expired=True)
        except (
            LeaseConflict,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            StoragePressure,
            subprocess.SubprocessError,
        ) as exc:
            logger.warning("常态录制待对账 run=%s error=%s", run_id, type(exc).__name__)


async def watch_expired(database: Database, root: Path) -> None:
    while True:
        try:
            await reconcile_expired(database, root)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            logger.warning("常态录制对账暂不可用 error=%s", type(exc).__name__)
        await asyncio.sleep(15)
