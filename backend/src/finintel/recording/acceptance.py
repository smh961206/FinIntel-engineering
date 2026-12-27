"""只读复核指定场或部署后的第一场。退出 0 表示封存与双轨回放通过，1 失败，2 未结束。"""

import argparse
import asyncio
import json
import logging
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from finintel.app_runtime import _database
from finintel.config.loader import load_effective_settings
from finintel.config.models import Role
from finintel.db.models import LiveSession, PlatformAccount, RecordingLease, RecordingRun
from finintel.db.session import Database
from finintel.secret_store.runtime import normalize_runtime_secrets

from .archive_check import audit
from .observation import observe
from .playback import LivePlayback, PlaybackSpan, joins_boundary, playback_index
from .quality import summarize
from .reconnect_evidence import ReconnectEvidence

_REASONS = frozenset(
    [
        "NETWORK",
        "TIMEOUT",
        "STREAM_ENDED",
        "OFFLINE",
        "AUTH_UNKNOWN",
        "AUTH_BLOCKED",
        "STATUS_STALE",
        "TARGET_CHANGED",
        "FAILURE",
        "PRECHECK",
        "PERMISSION_DENIED",
        "LIMITED",
        "REDIRECT_REJECTED",
        "NOT_FOUND",
        "FLV_UNAVAILABLE",
        "MANUAL_STOP",
        "DISK_FULL",
        "STORAGE_PRESSURE",
        "STORAGE",
        "SpoolTimelineError",
        "RecorderProcessFailed",
    ]
)


def _reason(run: RecordingRun) -> str:
    info = run.process_info
    if info.get("manual_stop"):
        return "MANUAL_STOP"
    for key in (
        "error_code",
        "media_failure_detail",
        "media_failure",
        "recoverable_failure",
        "stop_reason",
    ):
        value = info.get(key)
        if isinstance(value, str) and value in _REASONS:
            return value
    return "UNKNOWN"


def run_evidence(run: RecordingRun) -> dict[str, object]:
    """同运行重连是取流观测，不能据此推断回放中缺失的区间。"""
    info = run.process_info

    def number(key: str) -> int | None:
        value = info.get(key)
        return value if type(value) is int and value >= 0 else None

    count = number("stream_reconnect_count")
    validation = info.get("media_gap_validation")
    return {
        "run_no": run.run_no,
        "media_gap_validation": validation if validation in ("PENDING", "VERIFIED") else None,
        "stream_reconnect_count": count,
        "last_stream_gap_ms": (
            number("last_stream_gap_ms") if count and info.get("input_protocol") == "FLV" else None
        ),
        "last_stream_input_gap_ms": number("last_stream_input_gap_ms") if count else None,
        "last_stream_recovery_ms": number("last_stream_recovery_ms") if count else None,
    }


def _gap(span: PlaybackSpan) -> dict[str, object]:
    return {
        "start_ms": span.start_ms,
        "end_ms": span.end_ms,
        "cause": span.gap_cause or span.kind,
        "precision": span.gap_precision,
    }


def metrics(index: LivePlayback) -> dict[str, object]:
    """覆盖率只描述分片索引。片内双轨缺口与外层索引重叠，另列已知区间及待核验状态。"""
    items = index.items
    gaps: list[dict[str, object]] = []
    recorded = end = videos = joined = joined_ms = 0
    complete = bool(items) and index.live is None and not index.media_gap_pending
    for i, span in enumerate(items):
        stop = span.end_ms
        if stop is None or stop <= span.start_ms or span.start_ms != end:
            complete = False
        if stop is None:
            continue
        end = stop
        if span.kind == "VIDEO" and span.segment_id:
            recorded += stop - span.start_ms
            videos += 1
        elif joins_boundary(items, i):
            joined += 1
            joined_ms += stop - span.start_ms
        else:
            if span.kind != "GAP":
                complete = False
            gaps.append(_gap(span))
    return {
        "videos": videos,
        "indexed_video_ms": recorded if complete else None,
        "timeline_ms": end if complete else None,
        "indexed_coverage_pct": round(100 * recorded / end, 4) if complete and end else None,
        "joins": joined,
        "join_ms": joined_ms,
        "gaps": gaps,
        "media_gaps": [_gap(span) for span in index.media_gaps],
        "media_gap_pending": index.media_gap_pending,
    }


async def next_session(db: Database, since: datetime) -> UUID | None:
    if since.utcoffset() is None:
        raise ValueError("起点缺少时区")
    async with db.session_factory.begin() as tx:
        await tx.execute(text("SET TRANSACTION READ ONLY"))
        return await tx.scalar(
            select(LiveSession.id)
            .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
            .where(
                LiveSession.created_at >= since,
                PlatformAccount.platform.in_(("bilibili", "douyin")),
            )
            .order_by(LiveSession.created_at, LiveSession.id)
            .limit(1)
        )


async def inspect_session(db: Database, root: Path, sid: UUID) -> dict[str, object]:
    async with db.session_factory.begin() as tx:
        await tx.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        live, platform = (
            await tx.execute(
                select(LiveSession, PlatformAccount.platform)
                .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                .where(LiveSession.id == sid, PlatformAccount.platform.in_(("bilibili", "douyin")))
            )
        ).one()
        runs = list(
            await tx.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
            )
        )
        result: dict[str, object] = {
            "session": str(sid),
            "platform": platform,
            "state": live.state,
            "runs": len(runs),
            "run_evidence": [run_evidence(run) for run in runs],
            "reasons": dict(Counter(_reason(r) for r in runs)),
            "manual_review": any(
                any(
                    r.process_info.get(k)
                    for k in (
                        "reviewed_redirect_run",
                        "reviewed_spool_run",
                        "retry_precheck_run",
                        "restart_failed_run",
                        "video_backfill",
                        "manual_stop",
                    )
                )
                or bool(
                    r.process_info.get("ts_recovery")
                    and not r.process_info["ts_recovery"].get("automatic")
                )
                for r in runs
            ),
        }
        if live.state not in ("CLOSED", "INTERRUPTED"):
            return {**result, "result": "PENDING"}
        if any(run.process_info.get("deferred_archive") for run in runs):
            return {**result, "result": "PENDING"}
        if not runs:
            return {**result, "result": "NO_RECORDING"}
        # 让采集优先使用资源，不在其他博主录制期间开始解码。
        if await tx.scalar(
            select(RecordingLease.session_id)
            .where(RecordingLease.expires_at > func.clock_timestamp())
            .limit(1)
        ):
            return {**result, "result": "BUSY"}
    try:
        index = await playback_index(db, sid)
        result.update(metrics(index))
        if not result["videos"]:
            return {**result, "result": "NO_PLAYABLE_VIDEO"}
        if live.state != "CLOSED":
            return {**result, "result": "INTERRUPTED"}
        boundaries: list[ReconnectEvidence] = []
        code = await audit(
            db,
            root,
            sid,
            platform="douyin" if platform == "douyin" else "bilibili",
            boundaries=boundaries,
        )
        if code != 0 or result["indexed_coverage_pct"] is None:
            return {**result, "result": "INCONSISTENT"}
        # 补登或可用性变化时，拒绝把两个版本的证据拼到一份通过报告中。
        if await playback_index(db, sid) != index:
            return {**result, "result": "INDEX_CHANGED"}
        result["reconnections"] = [asdict(boundary) for boundary in boundaries]
        # 与录制诊断共用时间区间去重及证据完整性规则。片间空档已排除在分片时长外。
        result["video_without_gaps_ms"] = None
        recorded = result["indexed_video_ms"]
        if len(runs) == 1 and runs[0].state == "STOPPED" and isinstance(recorded, int):
            quality = summarize(
                live.detected_at,
                [runs[0].process_info],
                ((g.start_ms, g.end_ms) for g in index.media_gaps if g.end_ms is not None),
            )
            if quality and not quality.incomplete and quality.verified_gap_ms <= recorded:
                result["video_without_gaps_ms"] = recorded - quality.verified_gap_ms
    except SQLAlchemyError:
        raise
    except Exception as exc:
        return {**result, "result": "CHECK_FAILED", "error": type(exc).__name__}
    return {**result, "result": "ARCHIVE_DECODED"}


async def watch(db: Database, root: Path, sid: UUID | None, since: datetime | None) -> int:
    previous = ""
    while True:
        try:
            if sid is None:
                if since is None:
                    raise ValueError("缺少验收目标")
                sid = await next_session(db, since)
            report = await inspect_session(db, root, sid) if sid else {"result": "WAITING"}
        except SQLAlchemyError:
            if since is None:
                raise
            report = {"result": "DB_RETRY"}
        line = json.dumps(report, sort_keys=True, ensure_ascii=False)
        if line != previous:
            print(line, flush=True)
            previous = line
        if report["result"] not in ("WAITING", "PENDING", "BUSY", "DB_RETRY"):
            return 0 if report["result"] == "ARCHIVE_DECODED" else 1
        if since is None:
            return 2
        await asyncio.sleep(30)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--session", type=UUID)
    target.add_argument("--since", type=datetime.fromisoformat)
    target.add_argument("--observe", action="store_true", help="只读记录 72 小时运行样本")
    args = parser.parse_args()
    settings = normalize_runtime_secrets(load_effective_settings(role=Role.HEALTHCHECK))
    db = _database(settings)
    try:
        if args.observe:
            return await observe(db, settings.deployment.media_dir)
        return await watch(db, settings.deployment.media_dir, args.session, args.since)
    finally:
        await db.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as error:
        print("验收未完成", type(error).__name__, flush=True)
        raise SystemExit(1) from None
