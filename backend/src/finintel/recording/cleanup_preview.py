"""按场次和封存清单只读预览。不枚举目录，只持短时共享读锁，不写回收计划。"""

import asyncio
import hashlib
import json
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, RecordingRun, Setting, Task
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.history import visible
from finintel.live_media_cleanup import recording_media_delete_blocker

from .access import sealed_bytes
from .diagnostics import _folder
from .input_journal import InputEvidence, input_name
from .reclaim_status import (
    ENVELOPE_PREFIX,
    PLAN_PREFIX,
    RECOVERY_BLOCK,
    protections,
    recording_protected,
)
from .replicas import Boundaries, CoverageError, read_archive_manifest
from .retirement import LIVE_DELETE_PREFIX

type Format = Literal["MKV", "TS", "FLV", "MP4", "MPEGTS"]
_MAX_FILES = 8192
_MAX_RUNS = 32


class ReplicaGroup(BaseModel):
    run_no: int = Field(ge=1)
    kind: Format
    count: int = Field(ge=1)
    size_bytes: int = Field(ge=1)
    allocated_bytes: int | None = Field(ge=0)
    equivalence: Literal["ARCHIVE", "UNCHECKED", "MATCH", "MISMATCH"]
    reconstruction: Literal["ARCHIVE", "UNCHECKED", "EXACT", "FAILED"]


class LiveCleanupPreview(BaseModel):
    session_id: UUID
    checked_at: AwareDatetime
    blocks: list[str]
    groups: list[ReplicaGroup]
    candidate_bytes: int | None = Field(ge=0)
    releasable_bytes: int = Field(ge=0)


def _files(
    folder: Path, run: RecordingRun
) -> tuple[dict[Format, list[tuple[str, int]]], Boundaries]:
    manifest, videos, boundaries = read_archive_manifest(folder, run)
    pieces = manifest["segments"][len(videos) :]
    files: dict[Format, list[tuple[str, int]]] = {
        "MKV": [(v.name, v.size) for v in videos],
        "TS": [],
    }
    for i, (name, _, _, size) in enumerate(pieces):
        if name != f"spool-{i:06d}.ts":
            raise ValueError("分片名非法")
        files["TS"].append((name, size))
    raw = run.process_info.get("input_capture")
    if raw is not None or manifest.get("input_capture") is not None:
        proof = InputEvidence.from_metadata(raw)
        if (
            proof.name != input_name(proof.media_format)
            or manifest["input_capture"] != proof.metadata()
        ):
            raise ValueError("原始输入封存不完整")
        marker = sealed_bytes(folder, "capture-input.json", 1024**2)
        expected = proof.metadata()
        digest = expected.pop("manifest_sha256")
        if hashlib.sha256(marker).hexdigest() != digest or json.loads(marker) != {
            **expected,
            "run": str(run.id),
            "session": str(run.session_id),
            "fence": run.fence,
        }:
            raise ValueError("原始输入归属不符")
        formats: dict[str, Format] = {"flv": "FLV", "mp4": "MP4", "mpegts": "MPEGTS"}
        files[formats[proof.media_format]] = [
            (p.name, size)
            for p, size in zip(proof.paths(folder), proof.parts or (proof.size,), strict=True)
        ]
    elif run.process_info.get("input_checkpoint"):
        raise ValueError("缺少输入关闭标记")
    return files, boundaries


def inspect_run(
    folder: Path, run: RecordingRun, *, deadline: float, remaining: int
) -> tuple[list[ReplicaGroup], Boundaries]:
    groups = []
    if time.monotonic() > deadline:
        raise TimeoutError
    files, boundaries = _files(folder, run)
    if sum(map(len, files.values())) > remaining:
        raise TimeoutError
    with _folder(folder) as directory:
        for kind, rows in files.items():
            allocated: int | None = 0
            for name, size in rows:
                if time.monotonic() > deadline:
                    raise TimeoutError
                meta = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or meta.st_nlink != 1
                    or type(size) is not int
                    or size <= 0
                    or meta.st_size != size
                ):
                    raise ValueError("大小不符或文件不独占")
                blocks = getattr(meta, "st_blocks", None)
                allocated = (
                    allocated + blocks * 512
                    if allocated is not None and blocks is not None
                    else None
                )
            groups.append(
                ReplicaGroup(
                    run_no=run.run_no,
                    kind=kind,
                    count=len(rows),
                    size_bytes=sum(s for _, s in rows),
                    allocated_bytes=allocated,
                    equivalence="ARCHIVE" if kind == "MKV" else "UNCHECKED",
                    reconstruction="ARCHIVE" if kind == "MKV" else "UNCHECKED",
                )
            )
    return groups, boundaries


def _position(ms: int) -> str:
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d}.{millis:03d}"


def _verification_blocks(run: RecordingRun) -> list[str]:
    """只使用本次运行的结构化登记，不打开媒体，不回显日志或文件名。"""
    info = run.process_info
    reasons = []
    if info.get("independent_video_recovery") or info.get("recovered_video_end_ms") is not None:
        reasons.append("已恢复录像登记，仍需核对完整封存清单")
    if info.get("tail_unverified"):
        reasons.append("尾段尚未核验")
    if info.get("media_validation_state") == "PARTIAL":
        reasons.append("播放分片仅部分核验")
    batches = info.get("audio_unverified_batches")
    if batches:
        if isinstance(batches, list) and all(type(i) is int and 0 <= i < 1000000 for i in batches):
            # dispatch 按零起始编号登记，界面使用序数并保留排查用的原编号。
            label = "、".join(f"第 {i + 1} 批（编号 {i}）" for i in batches[:3])
            more = f"等 {len(batches)} 批" if len(batches) > 3 else ""
            reasons.append(f"音频{label}{more}尚未核验")
        else:
            reasons.append("存在未核验的音频批次")
    gaps = info.get("media_gaps")
    if info.get("media_gap_validation") != "VERIFIED" or not isinstance(gaps, list):
        reasons.append("缺少完整的双轨核验记录")
    elif gaps:
        ranges = []
        for gap in gaps[:3]:
            if not isinstance(gap, dict) or gap.get("reason") != "MEDIA_DISCONTINUITY":
                break
            left, right = gap.get("start_ms"), gap.get("end_ms")
            if type(left) is not int or type(right) is not int or not 0 <= left < right < 10**12:
                break
            ranges.append(f"{_position(left)} 至 {_position(right)}")
        if len(ranges) == min(3, len(gaps)):
            more = "，仅列前 3 处" if len(gaps) > 3 else ""
            reasons.append(f"检测到 {len(gaps)} 处双轨断点{more}（{'、'.join(ranges)}）")
        else:
            reasons.append("双轨断点记录需复核")
    if not reasons and (
        info.get("manifest") != "manifest.json"
        or any(
            info.get(key)
            for key in (
                "pending_final_sha256",
                "raw_recovery",
                "ts_recovery",
                "video_backfill",
                "stop_error_stage",
                "reclaimed_manifest_sha256",
                "media_validation_state",
            )
        )
    ):
        reasons.append("封存或恢复证据不完整")
    return [f"第 {run.run_no} 次运行 · {reason}" for reason in reasons]


async def dependency_blocks(db: AsyncSession, live: LiveSession) -> list[str]:
    """只查询登记状态。缺少逐文件证明时不得据此放行。"""
    sid = live.id
    checks = protections(sid)
    blocks = [
        label
        for label, value in zip(
            checks, (await db.execute(select(*checks.values()))).one(), strict=True
        )
        if value is not False
    ]
    if await recording_media_delete_blocker(db, live):
        blocks.append("媒体仍受锁定、占用或隔离保护")
    states = set(
        await db.scalars(select(Task.state).where(Task.content_id == live.content_id).distinct())
    )
    if states != {"SUCCESS"}:
        blocks.append("尚未确认相关任务全部成功")
    return blocks


async def _snapshot(database: Database, sid: UUID) -> tuple[list[str], list[RecordingRun]]:
    async with database.session() as db:
        await page_snapshot(db)
        live = await db.scalar(
            select(LiveSession).where(LiveSession.id == sid, visible("live", LiveSession.id))
        )
        if not live:
            raise HTTPException(404, "未找到直播会话")
        if await recording_protected(db):
            return ["有直播、监控状态未知、录制或有效租约，已跳过文件检查"], []
        if live.state != "CLOSED" or not live.ended_at or live.platform_state != "OFFLINE":
            return ["尚未确认关场，已跳过文件检查"], []
        if await db.scalar(
            select(Setting.id)
            .where(Setting.key.in_([PLAN_PREFIX + str(sid), LIVE_DELETE_PREFIX + str(sid)]))
            .limit(1)
        ):
            return ["已有回收或删除记录，已跳过文件检查"], []
        runs = list(
            await db.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
                .limit(_MAX_RUNS + 1)
            )
        )
        if not runs or len(runs) > _MAX_RUNS:
            return ["无录制记录或运行次数超过预览上限"], []
        blocks = await dependency_blocks(db, live)
        details = [reason for run in runs for reason in _verification_blocks(run)]
        keys = {ENVELOPE_PREFIX + str(run.id): run.run_no for run in runs}
        for key, state in await db.execute(
            select(Setting.key, Setting.value["state"].astext).where(Setting.key.in_(keys.keys()))
        ):
            if state != "READY":
                reason = "封装尚未提交" if state == "PENDING" else "封装校验异常"
                details.append(f"第 {keys[key]} 次运行{reason}，保留全部副本")
        if RECOVERY_BLOCK in blocks or details:
            return ["封存或恢复证据不完整，已跳过文件检查", *details, *blocks], []
        return blocks, runs


def _stamp(runs: list[RecordingRun]) -> list[tuple[UUID, int, int, str, object]]:
    return [(r.id, r.fence, r.run_no, r.state, r.process_info) for r in runs]


async def cleanup_preview(database: Database, root: Path, sid: UUID) -> LiveCleanupPreview:
    preview, notes = await inventory(database, root, sid)
    preview.blocks.extend(notes)
    return preview


async def inventory(
    database: Database, root: Path, sid: UUID
) -> tuple[LiveCleanupPreview, list[str]]:
    """片界提示不阻止隔离样本的深入比对，其他保护一律优先。"""
    notes: list[str] = []
    blocks, runs = await _snapshot(database, sid)
    groups: list[ReplicaGroup] = []
    deadline = time.monotonic() + 2
    remaining = _MAX_FILES
    for index, run in enumerate(runs):
        if index:
            async with database.session() as db:
                await page_snapshot(db)
                if await recording_protected(db):
                    blocks = ["核对期间出现录制保护，已停止文件检查"]
                    notes.clear()
                    groups.clear()
                    break
        try:
            rows, boundaries = await asyncio.to_thread(
                inspect_run, root / run.id.hex, run, deadline=deadline, remaining=remaining
            )
            remaining -= sum(g.count for g in rows)
            groups.extend(rows)
            if boundaries.maximum_ms:
                notes.append(
                    f"第 {run.run_no} 次运行存在片界间隔（MKV {boundaries.video} 处、"
                    f"TS {boundaries.spool} 处，最大 {boundaries.maximum_ms} 毫秒）。"
                    "已统计大小，仍需保留副本"
                )
        except CoverageError as exc:
            blocks.append(f"第 {run.run_no} 次运行{exc}，保留副本")
        except TimeoutError:
            blocks.append("超出只读预览上限，未汇总副本大小")
            break
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            RecursionError,
        ):
            blocks.append(f"第 {run.run_no} 次运行的清单、文件大小或独占性无法确认")
    if runs:
        current, latest = await _snapshot(database, sid)
        if _stamp(runs) != _stamp(latest):
            groups = []
            notes = []
            blocks = current or ["核对期间录制状态变化，请刷新"]
        else:
            blocks = list(dict.fromkeys([*blocks, *current]))
    complete = bool(groups) and len({g.run_no for g in groups}) == len(runs)
    preview = LiveCleanupPreview(
        session_id=sid,
        checked_at=datetime.now(UTC),
        blocks=blocks,
        groups=groups,
        candidate_bytes=sum(g.size_bytes for g in groups if g.kind != "MKV") if complete else None,
        releasable_bytes=0,
    )
    return preview, notes
