"""ADR-065 单场只读验收。退出 2 表示未下播或录制保护中，3 表示缺少断流样本，1 表示核验失败。"""

import argparse
import asyncio
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.app_runtime import RuntimeContext
from finintel.auth.platform_credentials import Platform
from finintel.config.models import Role
from finintel.db.models import (
    AuditLog,
    DomainEvent,
    LiveSession,
    MediaBlob,
    PlatformAccount,
    RecordingRun,
)
from finintel.db.session import Database
from finintel.recording.flv_retry import RecordingBusy, idle_probe, require_idle
from finintel.recording.lease import TS_VIDEO, Video
from finintel.recording.media_discontinuity import scan_media_gaps
from finintel.recording.playback import LivePlayback, _derive, _videos, playback_index
from finintel.recording.reclaim_status import recording_protected
from finintel.recording.reconcile import verify_prefix
from finintel.recording.reconnect_evidence import ReconnectEvidence, reconnect_evidence
from finintel.recording.replicas import rebuild
from finintel.recording.retirement import session_has_retired_recording
from finintel.recording.retry import (
    RECOVERABLE_CAPTURE_FAILURES,
    AuthRecovery,
    automatic_retry,
    retryable_enter,
    retryable_preflight_status,
    retryable_reflow,
    stable_run,
)
from finintel.recording.tail import _final, verify_tail
from finintel.runtime.models import EventTopic, LivePayload


def archive_platform(requested: Platform | None, detected: str) -> Platform:
    """默认按会话实际归属选择平台，显式参数只用于防止核验错对象。"""
    actual = cast(Platform, detected)
    if actual not in ("bilibili", "douyin"):
        raise ValueError("会话平台无效")
    if requested is not None and requested != actual:
        raise ValueError("会话平台不符")
    return actual


def check_timeline(index: LivePlayback, events: list[LivePayload]) -> int:
    spans = index.items
    if (
        not spans
        or spans[0].start_ms != 0
        or spans[-1].kind != "VIDEO"
        or any(s.kind == "UNAVAILABLE" or s.end_ms is None or s.end_ms <= s.start_ms for s in spans)
        or any(a.end_ms != b.start_ms for a, b in pairwise(spans))
    ):
        raise ValueError("回放时间轴不完整")
    duration = sum(
        s.end_ms - s.start_ms for s in spans if s.kind == "VIDEO" and s.end_ms is not None
    )
    if (
        len(events) != 1
        or events[0].session_id != index.session_id
        or events[0].recording_state not in ("STOPPED", "FAILED", "INTERRUPTED")
        or events[0].session_state != "CLOSED"
        or events[0].recorded_ms != duration
    ):
        raise ValueError("下播事件或实录时长不符")
    return duration


def check_correction(
    events: list[LivePayload], corrections: list[LivePayload], added_ms: int
) -> list[LivePayload]:
    """保留原下播事件，补登记必须有对应的后续更正，时长仅增加核验片段之和。"""
    if (
        added_ms <= 0
        or len(events) != 1
        or len(corrections) != 1
        or corrections[0]
        != events[0].model_copy(update={"recorded_ms": events[0].recorded_ms + added_ms})
    ):
        raise ValueError("补登记事件与原下播事件不匹配")
    return corrections


def check_deferred_corrections(
    events: list[LivePayload],
    corrections: list[tuple[int, LivePayload]],
    deferred: dict[int, int],
    legacy_ms: int,
) -> list[LivePayload]:
    """逐事件校对原下播投影，只允许每个已审计补登事件增加本次实录时长。"""
    pending = dict(deferred)
    for event_id, payload in corrections:
        if event_id in pending:
            addition = pending.pop(event_id)
        else:
            # 兼容单次完整尾片/历史片段补登记。新封存事件必须逐一匹配。
            addition, legacy_ms = legacy_ms, 0
        events = check_correction(events, [payload], addition)
    if pending or legacy_ms:
        raise ValueError("缺少补登记更正事件")
    return events


def check_independent_additions(
    evidence: dict[str, dict[str, Any]], audits: Iterable[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    """只承认与本次运行、CSV 和逐片证据完全一致的关场后独立补登。"""
    pending = dict(evidence)
    additions: dict[str, dict[str, int]] = {}
    for log in audits:
        run = log["run"]
        if "after_end" not in log and run not in evidence:
            continue  # 关场前的独立核验不构成更正。
        proof = pending.pop(run, None)
        if not proof or log != {"run": run, **proof}:
            raise ValueError("独立录像补登记审计不匹配")
        correction = proof.get("after_end")
        if (
            not isinstance(correction, dict)
            or set(correction) != {"event_id", "added_ms"}
            or any(type(n) is not int or n <= 0 for n in correction.values())
            or correction["added_ms"] != sum(v["end_ms"] - v["start_ms"] for v in proof["videos"])
        ):
            raise ValueError("独立录像补登记更正依据不符")
        additions[run] = correction
    if pending:
        raise ValueError("缺少独立录像补登记审计")
    return additions


def check_reconnections(
    index: LivePlayback,
    sealed: list[RecordingRun],
    *,
    require_automatic: bool = False,
    failed_runs: tuple[RecordingRun, ...] = (),
) -> list[tuple[int, int]]:
    """对照录制代次和回放边界。只能核验已登记的断流，不能由缺口推断断流来自平台。"""
    gaps = {(s.start_ms, s.end_ms): s for s in index.items if s.kind == "GAP"}
    found: list[tuple[int, int]] = []
    for position, (prior, current) in enumerate(pairwise(sealed)):
        info = current.process_info
        skipped = [r for r in failed_runs if prior.run_no < r.run_no < current.run_no]
        if info.get("network_retry_run") or (skipped and not info.get("retry_precheck_run")):
            if not skipped or not info.get("network_retry_run"):
                raise ValueError("缺少网络重试证据")
            chain = [prior, *skipped, current]
            for source, dest in pairwise(chain):
                identity = dest.process_info.get("auto_identity")
                retry = automatic_retry(
                    source,
                    str(identity),
                    dest.started_at,
                    auth_recovery=AuthRecovery.read(dest.process_info.get("auth_recovery")),
                    reviewed_auth=source.id
                    if dest.process_info.get("reviewed_auth_run") == str(source.id)
                    else None,
                )
                if (
                    not retry
                    or retry.anchor != prior.id
                    or not identity
                    or dest.session_id != prior.session_id
                    or dest.run_no != source.run_no + 1
                    or dest.fence <= source.fence
                    or dest.process_info.get("reconnect_attempt") != retry.attempt
                    or dest.process_info.get("retry_since") != retry.since.isoformat()
                    or (
                        source != prior
                        and (
                            source.state != "FAILED"
                            or dest.process_info.get("network_retry_run") != str(source.id)
                        )
                    )
                ):
                    raise ValueError("网络重试链不匹配")
        recovered = prior.process_info.get("recovered_video_end_ms")
        left = recovered or prior.process_info["last_end_ms"]
        right = info["start_ms"]
        handoff = info.get("previous_input_reserved_ms", left)
        if "previous_input_reserved_ms" in info:
            reservation = prior.process_info.get("input_reservation")
            if (
                type(handoff) is not int
                or not isinstance(reservation, dict)
                or reservation.get("kind") != "INPUT_V1"
                or reservation.get("end_ms") != handoff
                or reservation.get("input") != prior.process_info.get("input_capture")
                or handoff > right
            ):
                raise ValueError("原件预约修正证据不符")
        cause = info.get("gap_reason")
        if (
            prior.session_id != index.session_id
            or current.session_id != index.session_id
            or current.run_no
            != prior.run_no + (2 if info.get("retry_precheck_run") else 1 + len(skipped))
            or current.fence <= prior.fence
            or info.get("continued_from") != str(prior.id)
            or info.get("previous_end_ms") != left
            or not prior.ended_at
            or current.started_at < prior.ended_at
            or right < left
            or cause not in ("CAPTURE_PAUSE", "DISCONNECT")
            # 停录到续录的估算在取得新租约之前完成，不能超过两次运行间隔。
            or (
                not recovered
                and timedelta(milliseconds=right - handoff) > current.started_at - prior.ended_at
            )
            or (
                position == 0
                and cause == "DISCONNECT"
                and prior.process_info.get("continuous") is not True
            )
        ):
            raise ValueError("续录来源或代次不符")
        if prior.process_info.get("stop_reason") == "AUTH_BLOCKED" and (
            require_automatic
            or "auth_recovery" in (skipped[0] if skipped else current).process_info
        ):
            successor = skipped[0] if skipped else current
            if (
                cause != "DISCONNECT"
                or right <= left
                or successor.process_info.get("retry_policy") != "douyin_enter_v1"
                or successor.process_info.get("continued_from") != str(prior.id)
                or not retry_launch(prior, successor)
            ):
                raise ValueError("自动续录授权恢复缺少同场复核或缺口证据")
        if right == left:
            # 同毫秒衔接没有可供播放器验证的空档。
            continue
        gap = gaps.pop((left, right), None)
        if (
            not gap
            or gap.gap_cause != cause
            or gap.gap_precision != "WALL_CLOCK_ESTIMATE"
            or info.get("gap_precision", "WALL_CLOCK_ESTIMATE") != gap.gap_precision
            or {"start_ms": left, "end_ms": right, "reason": cause, "precision": gap.gap_precision}
            not in info.get("gaps", [])
        ):
            raise ValueError("续录空档与回放索引不一致")
        if cause == "DISCONNECT":
            if any(
                r.process_info.get("synthetic") is not False
                or r.process_info.get("media_requested") is not True
                or (r.state != "STOPPED" and not r.process_info.get("recovered_video_end_ms"))
                for r in (prior, current)
            ):
                raise ValueError("缺少真实取流封存证据")
            if require_automatic:
                previous = prior.process_info.get("reconnect_attempt")
                attempt = info.get("reconnect_attempt")
                reason = prior.process_info.get("stop_reason")
                reviewed_auth = (
                    info.get("reviewed_auth_run") == str(skipped[-1].id)
                    if skipped
                    else info.get("reviewed_auth_run") == str(prior.id)
                )
                reviewed_sealed_auth = reviewed_auth and not skipped
                if (
                    type(previous) is not int
                    or type(attempt) is not int
                    or previous < 0
                    or attempt
                    != (
                        previous
                        if reviewed_sealed_auth
                        else (0 if stable_run(prior) else previous) + 1 + len(skipped)
                    )
                    or prior.process_info.get("manual_stop")
                    or (
                        reason
                        not in (
                            "AUTH_UNKNOWN",
                            "AUTH_BLOCKED",
                            "STATUS_STALE",
                            "TIMEOUT",
                            "STREAM_ENDED",
                            "NETWORK",
                            "STORAGE",
                        )
                        and not (
                            prior.process_info.get("orphaned_at")
                            and automatic_retry(
                                prior, str(info.get("auto_identity")), current.started_at
                            )
                        )
                        and not (
                            recovered
                            and prior.process_info.get("recoverable_failure")
                            in RECOVERABLE_CAPTURE_FAILURES
                        )
                    )
                ):
                    raise ValueError("缺少新版自动续录证据")
            found.append((left, right))
    if any(g.gap_cause == "DISCONNECT" for g in gaps.values()):
        raise ValueError("断流缺少对应的续录运行")
    return found


def retry_launch(previous: RecordingRun, failed: RecordingRun) -> bool:
    """尾部预检失败必须能由前一条运行按自动重试规则解释，不要求存在后继封存。"""
    info = failed.process_info
    identity = info.get("auto_identity")
    if not isinstance(identity, str) or not identity or not failed.started_at:
        return False
    policy = info.get("retry_policy")
    reviewed_redirect = (
        previous.id
        if policy == "bili_incident_v1" and info.get("reviewed_redirect_run") == str(previous.id)
        else None
    )
    reviewed_douyin = (
        previous.id
        if policy == "douyin_enter_v1"
        and str(previous.id) in (info.get("reviewed_spool_run"), info.get("reviewed_redirect_run"))
        else None
    )
    reviewed_auth = (
        previous.id
        if policy == "douyin_enter_v1" and info.get("reviewed_auth_run") == str(previous.id)
        else None
    )
    resume = automatic_retry(
        previous,
        identity,
        failed.started_at,
        reviewed_redirect=reviewed_redirect,
        reviewed_douyin=reviewed_douyin,
        reviewed_auth=reviewed_auth,
        auth_recovery=AuthRecovery.read(info.get("auth_recovery")),
    )
    if not resume or info.get("reconnect_attempt") != resume.attempt:
        return False
    if reviewed_redirect or reviewed_douyin:
        if info.get("retry_since") is not None:
            return False
    elif info.get("retry_since") != resume.since.isoformat():
        return False
    if previous.state == "FAILED":
        return info.get("network_retry_run") == str(previous.id)
    return info.get("network_retry_run") is None


def check_run(
    root: Path,
    run: RecordingRun,
    rows: list[tuple[Video, MediaBlob]],
    *,
    check_idle: Callable[[], None] | None = None,
    restored_from: dict[str, Any] | None = None,
) -> None:
    from .access import media_directory

    info = run.process_info
    elapsed = info.get("input_elapsed_ms")
    if (
        type(elapsed) is int
        and elapsed > 0
        and (not rows or rows[-1][0].end_ms < info["start_ms"] + elapsed - 1000)
    ):
        raise ValueError("正式录像尚未覆盖已保存的原始输入时长")
    if info.get("media_gap_validation") == "PENDING":
        raise ValueError("媒体缺口待核验")
    if (
        run.state == "INTERRUPTED"
        and info.get("recovered_video_end_ms")
        and info.get("ts_recovery")
        and (info.get("input_capture") or info.get("input_checkpoint"))
        and not info.get("video_tail_recovery")
        and type(elapsed) is not int
    ):
        raise ValueError("原始输入仍有待核验尾段，不能验收回退前缀")
    with media_directory(root / run.id.hex):
        if check_idle:
            check_idle()
        _check_locked(root, run, rows, check_idle=check_idle, restored_from=restored_from)


def _check_locked(
    root: Path,
    run: RecordingRun,
    rows: list[tuple[Video, MediaBlob]],
    *,
    check_idle: Callable[[], None] | None = None,
    restored_from: dict[str, Any] | None = None,
) -> None:
    info = run.process_info
    if info.get("media_gap_validation") == "VERIFIED":
        joins: list[list[int]] = []
        actual = scan_media_gaps(
            root / run.id.hex,
            tuple(v for v, _ in rows),
            info["start_ms"],
            audio_joins=joins,
            check_idle=check_idle,
        )
        if [asdict(gap) for gap in actual] != info.get("media_gaps"):
            raise ValueError("媒体缺口核验与运行证据不一致")
        if "audio_joins" in info and info["audio_joins"] != joins:
            raise ValueError("音频片界核验与运行证据不一致")
    if run.state == "INTERRUPTED" and info.get("recovered_video_end_ms"):
        verify_prefix(root, run, check_idle=check_idle)
        tail = verify_tail(root, run, check_idle=check_idle)
        if (
            not tail.videos
            or tail.videos != tuple(v for v, _ in rows)
            or tail.videos[-1].end_ms != info["recovered_video_end_ms"]
        ):
            raise ValueError("恢复录像前缀登记不一致")
        for video, blob in rows:
            if check_idle:
                check_idle()
            check_clip(root, blob, video.start_ms - info["start_ms"])
        if info.get("media_validation_state") == "PARTIAL":
            print("独立恢复的录像已核验，部分 TS 待复核")
        return
    if info.get("manifest") != "manifest.json" or not rows:
        raise ValueError("未登记封存录像")
    # 恢复器的 audio_batches 仅计算完整滚动批次。最终登记还包含不足五片的尾批。
    identity = RecordingRun(
        id=run.id,
        session_id=run.session_id,
        fence=run.fence,
        process_info={
            "start_ms": info["start_ms"],
            "raw_recovery": info.get("raw_recovery"),
            "input_capture": info.get("input_capture"),
        },
    )
    folder = root / run.id.hex
    if restored_from is not None or (
        info.get("synthetic") is True
        and (
            info.get("reclaimed_manifest_sha256") == info["manifest_sha256"]
            or "reclaimed_envelope" in info
        )
    ):
        # 不能只凭核销标记放行，仍须从保留录像重建并逐片验证原清单。
        with TemporaryDirectory() as temp:
            rebuilt = Path(temp).resolve()
            if restored_from is not None or "reclaimed_envelope" in info:
                from .envelope_store import restore

                restore(
                    folder,
                    run,
                    restored_from if restored_from is not None else info["reclaimed_envelope"],
                    rebuilt,
                )
            else:
                rebuild(folder, run, rebuilt, include_input=info["reclaimed_input"])
            from .access import sealed_bytes

            (rebuilt / "manifest.json").write_bytes(
                sealed_bytes(folder, "manifest.json", 4 * 1024**2)
            )
            videos, batches, partial = _final(
                rebuilt, identity, info["manifest_sha256"], check_idle=check_idle
            )
    else:
        videos, batches, partial = _final(
            folder, identity, info["manifest_sha256"], check_idle=check_idle
        )
    if (
        batches != info["audio_batches"]
        or videos != tuple(v for v, _ in rows)
        or videos[0].start_ms != info["start_ms"]
        or videos[-1].end_ms != info["last_end_ms"]
        or partial != (info.get("media_validation_state") == "PARTIAL")
    ):
        raise ValueError("最终清单和媒体登记不一致")
    for video, blob in rows:
        if check_idle:
            check_idle()
        check_clip(root, blob, video.start_ms - info["start_ms"])
    if partial:
        print("录像已独立核验，部分 TS 待复核")


def check_clip(root: Path, blob: MediaBlob, offset_ms: int) -> None:
    """复用回放派生路径，完整解码音视频两轨。"""
    with TemporaryDirectory() as temp:
        output = Path(temp) / "play.mp4"
        _derive(root, blob, output, offset_ms)
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-threads",
                "1",
                "-protocol_whitelist",
                "file",
                "-i",
                str(output),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-f",
                "null",
                "-",
            ],
            check=True,
            timeout=180,
            stderr=subprocess.DEVNULL,
        )


async def closed_events(
    tx: AsyncSession, sid: UUID, sealed: list[RecordingRun]
) -> tuple[list[LivePayload], dict[str, dict[str, int]]]:
    """封存验收和副本核验共用原始下播事件、逐次补登记及其审计。"""
    payloads = await tx.scalars(
        select(DomainEvent.payload).where(
            DomainEvent.topic == EventTopic.LIVE_ENDED.value, DomainEvent.object_id == sid
        )
    )
    events = [LivePayload.model_validate(p) for p in payloads]
    changes = [
        r.process_info["video_backfill"] for r in sealed if r.process_info.get("video_backfill")
    ]
    tail_changes = [
        r.process_info["video_tail_recovery"]
        for r in sealed
        if r.process_info.get("video_tail_recovery", {}).get("after_live_end") is True
    ]
    deferred = {
        str(r.id): r.process_info["deferred_after_end"]
        for r in sealed
        if r.process_info.get("deferred_after_end")
    }
    independent = {
        str(r.id): proof
        for r in sealed
        if (proof := r.process_info.get("independent_video_recovery")) and "after_end" in proof
    }
    after_end = dict(deferred)
    if independent:
        if independent.keys() & deferred.keys():
            raise ValueError("同一运行存在多种整批补登记")
        logs = await tx.scalars(
            select(AuditLog.changes).where(
                AuditLog.operation == "recording.independent_video_recovery",
                AuditLog.object_id == sid,
            )
        )
        after_end.update(check_independent_additions(independent, logs))
    if changes or tail_changes or after_end:
        deferred_audits = await tx.scalars(
            select(AuditLog.changes).where(
                AuditLog.operation == "recording.deferred_archive",
                AuditLog.object_id == sid,
            )
        )
        audited = [log for log in deferred_audits if log.get("after_end")]
        if (
            len(audited) != len(deferred)
            or {log["run"]: log["after_end"] for log in audited} != deferred
        ):
            raise ValueError("旧运行补登记审计不匹配")
        additions = {item["event_id"]: item["added_ms"] for item in after_end.values()}
        if len(additions) != len(after_end):
            raise ValueError("整批补登记更正事件重复")
        audits = await tx.scalars(
            select(AuditLog.changes).where(
                AuditLog.operation == "recording.video_backfill", AuditLog.object_id == sid
            )
        )
        recorded = [item for log in audits for item in log["runs"]]
        if recorded != [{k: v for k, v in change.items() if k != "videos"} for change in changes]:
            raise ValueError("补登记审计不匹配")
        tail_audits = await tx.scalars(
            select(AuditLog.changes).where(
                AuditLog.operation == "recording.video_tail_recovery",
                AuditLog.object_id == sid,
            )
        )
        tail_recorded = [item for log in tail_audits for item in log["runs"]]
        if tail_recorded != [
            {k: v for k, v in change.items() if k not in ("videos", "after_live_end")}
            for change in tail_changes
        ]:
            raise ValueError("完整尾片恢复审计不匹配")
        added = sum(
            v["end_ms"] - v["start_ms"]
            for change in [*changes, *tail_changes]
            for v in change["videos"]
        )
        ended_id = (
            select(DomainEvent.event_id)
            .where(DomainEvent.topic == EventTopic.LIVE_ENDED.value, DomainEvent.object_id == sid)
            .scalar_subquery()
        )
        corrections = await tx.execute(
            select(DomainEvent.event_id, DomainEvent.payload)
            .where(
                DomainEvent.topic == EventTopic.LIVE_RECORDING_UPDATED.value,
                DomainEvent.object_id == sid,
                DomainEvent.event_id > ended_id,
            )
            .order_by(DomainEvent.event_id)
        )
        events = check_deferred_corrections(
            events,
            [(key, LivePayload.model_validate(p)) for key, p in corrections],
            additions,
            added,
        )
    return events, after_end


async def audit(
    db: Database,
    root: Path,
    sid: UUID,
    *,
    require_disconnect: bool = False,
    platform: Platform | None = None,
    boundaries: list[ReconnectEvidence] | None = None,
) -> int:
    async with db.session_factory.begin() as tx:
        await tx.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        live_row = (
            await tx.execute(
                select(LiveSession, PlatformAccount.platform)
                .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                .where(LiveSession.id == sid)
            )
        ).one()
        live, detected = live_row
        platform = archive_platform(platform, detected)
        if await session_has_retired_recording(tx, sid):
            raise ValueError("本场含已删除的录制，无法验收整场封存")
        runs = (
            await tx.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
            )
        ).all()
        if not runs or any(r.process_info.get("synthetic") is not False for r in runs):
            raise ValueError("没有真实录制记录")
        if live.state in ("ACTIVE", "SUSPECT_END", "FINALIZING") and runs[-1].state != "FAILED":
            print("待下播确认", live.state, live.platform_state, runs[-1].state)
            return 2
        if await recording_protected(tx):
            print("其他直播或录制受保护，暂停验收")
            return 2
        if (
            live.state != "CLOSED"
            or live.platform_state != "OFFLINE"
            or not live.ended_at
            or any(not r.ended_at or r.ended_at > live.ended_at for r in runs)
        ):
            raise ValueError("未正常下播或录制未结束")
        sealed = [
            r
            for r in runs
            if r.state == "STOPPED"
            or (r.state == "INTERRUPTED" and r.process_info.get("recovered_video_end_ms"))
        ]
        if (
            not sealed
            or (len(sealed) == 1 and sealed[0].process_info.get("continuous") is not True)
            or any(r not in sealed and r.state != "FAILED" for r in runs)
        ):
            raise ValueError("持续录制链不完整")
        for failed in (r for r in runs if r.state == "FAILED" and r.run_no > sealed[0].run_no):
            has_followup = any(
                r.run_no == failed.run_no + 1
                and (
                    r.process_info.get("retry_precheck_run") == str(failed.id)
                    or r.process_info.get("network_retry_run") == str(failed.id)
                )
                for r in runs
            )
            previous = next((r for r in runs if r.run_no == failed.run_no - 1), None)
            if (
                failed.process_info.get("stop_reason") != "PRECHECK"
                or (
                    has_followup
                    and failed.process_info.get("media_requested") is not True
                    and not retryable_preflight_status(failed)
                    and not (
                        platform == "douyin"
                        and (retryable_enter(failed) or retryable_reflow(failed))
                    )
                )
                or any(
                    key in failed.process_info
                    for key in ("pid", "media_started", "manifest", "error_code")
                )
                or (
                    not has_followup
                    and (
                        failed is not runs[-1]
                        or previous is None
                        or not retry_launch(previous, failed)
                    )
                )
            ):
                raise ValueError("中间失败运行没有明确复核关系")
        events, after_end = await closed_events(tx, sid, sealed)
        groups: dict[UUID, list[tuple[Video, MediaBlob]]] = {r.id: [] for r in sealed}
        rows = await tx.execute(_videos(sid))
        for seg, _, blob, run, _ in sorted(rows, key=lambda row: row[0].start_ms):
            group = groups[run.id]
            name = (
                TS_VIDEO
                if run.process_info.get("ts_recovery") and not group
                else f"video-{len(group):06d}.mkv"
            )
            if blob.relative_path != f"{run.id.hex}/{name}":
                recovered_name = f"recovered-tail-{len(group):06d}.mkv"
                evidence = run.process_info.get("video_tail_recovery", {}).get(
                    "videos", []
                ) + run.process_info.get("raw_recovery", {}).get("videos", [])
                if blob.relative_path != f"{run.id.hex}/{recovered_name}" or not any(
                    isinstance(item, dict)
                    and item.get("name") == recovered_name
                    and item.get("digest") == blob.sha256
                    for item in evidence
                ):
                    raise ValueError("录像路径不符")
                name = recovered_name
            group.append(
                (Video(name, blob.sha256, blob.size_bytes, seg.start_ms, seg.end_ms), blob)
            )
        for run_id, group in groups.items():
            if str(run_id) in after_end and after_end[str(run_id)]["added_ms"] != sum(
                v.end_ms - v.start_ms for v, _ in group
            ):
                raise ValueError("整批补登记时长与录像不符")
        from .reclaim import completed_records

        try:
            restored = await completed_records(tx, live, runs)
        except RecordingBusy:
            print("副本计划尚未完成，暂缓封存复验")
            return 2
    index = await playback_index(db, sid)
    expected_media_gaps = sorted(
        (g["start_ms"], g["end_ms"])
        for run in sealed
        for g in run.process_info.get("media_gaps", [])
    )
    if expected_media_gaps != [(g.start_ms, g.end_ms) for g in index.media_gaps]:
        raise ValueError("媒体缺口登记与回放索引不一致")
    duration = check_timeline(index, events)
    recovered = check_reconnections(
        index,
        sealed,
        require_automatic=require_disconnect,
        failed_runs=tuple(r for r in runs if r.state == "FAILED"),
    )
    registered = [(v.start_ms, v.end_ms) for r in sealed for v, _ in groups[r.id]]
    if registered != [(s.start_ms, s.end_ms) for s in index.items if s.kind == "VIDEO"]:
        raise ValueError("封存片段与回放时间轴不一致")
    try:
        check_idle = idle_probe(db)
        for run in sealed:
            await asyncio.to_thread(
                check_run,
                root,
                run,
                groups[run.id],
                check_idle=check_idle,
                restored_from=restored[run.id][0] if restored else None,
            )
        await require_idle(db)
        observations = await asyncio.to_thread(reconnect_evidence, root, sealed)
        await require_idle(db)
    except RecordingBusy:
        print("录制保护已触发，暂停验收")
        return 2
    if boundaries is not None:
        boundaries.extend(observations)
    print("封存验收通过", len(sealed), "次", sum(map(len, groups.values())), "片", duration, "ms")
    if expected_media_gaps:
        print("已登记原始媒体缺口（毫秒）", expected_media_gaps)
    print("已登记断流续录区间（毫秒）", recovered)
    if observations:
        print(
            "续录运行号、回放估算间隔(ms)、媒体接收间隔(ms)、跳过的 HLS 序号数、源双轨 PTS 空档(ms)"
        )
        for boundary in observations:
            print(*(v if v is not None else "未知" for v in asdict(boundary).values()))
    if require_disconnect and not recovered:
        print("缺少同场断流续录样本")
        return 3
    return 0


async def main(sid: UUID, *, require_disconnect: bool = False) -> int:
    runtime = await RuntimeContext.build(Role.API)
    try:
        return await audit(
            runtime.database,
            runtime.settings.deployment.media_dir,
            sid,
            require_disconnect=require_disconnect,
        )
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    parser.add_argument(
        "--require-disconnect", action="store_true", help="缺少跨运行断流样本时退出 3"
    )
    args = parser.parse_args()
    try:
        raise SystemExit(
            asyncio.run(main(args.session, require_disconnect=args.require_disconnect))
        )
    except Exception as exc:
        print("封存核验失败", type(exc).__name__)
        raise SystemExit(1) from None
