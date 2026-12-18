"""ADR-065 单场只读验收。退出 2 表示未下播，1 表示核验失败。"""

import argparse
import asyncio
import subprocess
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from sqlalchemy import func, select, text

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
from finintel.db.models import (
    DomainEvent,
    LiveSession,
    MediaBlob,
    PlatformAccount,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database
from finintel.recording.lease import Video
from finintel.recording.playback import LivePlayback, _derive, _videos, playback_index
from finintel.recording.tail import _final
from finintel.runtime.models import EventTopic, LivePayload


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
    if len(events) != 1 or events[0] != LivePayload(
        session_id=index.session_id,
        recording_state="STOPPED",
        session_state="CLOSED",
        recorded_ms=duration,
    ):
        raise ValueError("下播事件或实录时长不符")
    return duration


def check_run(root: Path, run: RecordingRun, rows: list[tuple[Video, MediaBlob]]) -> None:
    info = run.process_info
    if info.get("manifest") != "manifest.json" or not rows:
        raise ValueError("未登记封存录像")
    # 恢复器的 audio_batches 仅计算完整滚动批次。最终登记还包含不足五片的尾批。
    identity = RecordingRun(
        id=run.id,
        session_id=run.session_id,
        fence=run.fence,
        process_info={"start_ms": info["start_ms"]},
    )
    videos, batches = _final(root / run.id.hex, identity, info["manifest_sha256"])
    if (
        batches != info["audio_batches"]
        or videos != tuple(v for v, _ in rows)
        or videos[0].start_ms != info["start_ms"]
        or videos[-1].end_ms != info["last_end_ms"]
    ):
        raise ValueError("最终清单和媒体登记不一致")
    for video, blob in rows:
        with TemporaryDirectory() as temp:
            output = Path(temp) / "play.mp4"
            _derive(root, blob, output, video.start_ms - info["start_ms"])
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


async def audit(db: Database, root: Path, sid: UUID) -> int:
    async with db.session_factory.begin() as tx:
        await tx.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        live = (
            await tx.scalars(
                select(LiveSession)
                .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
                .where(LiveSession.id == sid, PlatformAccount.platform == "bilibili")
            )
        ).one()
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
        lease = await tx.scalar(
            select(RecordingLease).where(
                RecordingLease.session_id == sid, RecordingLease.expires_at > func.clock_timestamp()
            )
        )
        if (
            live.state != "CLOSED"
            or live.platform_state != "OFFLINE"
            or not live.ended_at
            or lease
            or any(not r.ended_at or r.ended_at > live.ended_at for r in runs)
        ):
            raise ValueError("未正常下播或录制未结束")
        sealed = [r for r in runs if r.state == "STOPPED"]
        if (
            len(sealed) < 2
            or runs[-len(sealed) :] != sealed
            or any(r.state != "FAILED" for r in runs[: -len(sealed)])
            or any(b.process_info.get("continued_from") != str(a.id) for a, b in pairwise(sealed))
        ):
            raise ValueError("持续录制链不完整")
        payloads = await tx.scalars(
            select(DomainEvent.payload).where(
                DomainEvent.topic == EventTopic.LIVE_ENDED.value, DomainEvent.object_id == sid
            )
        )
        events = [LivePayload.model_validate(p) for p in payloads]
        groups: dict[UUID, list[tuple[Video, MediaBlob]]] = {r.id: [] for r in sealed}
        rows = await tx.execute(_videos(sid))
        for seg, _, blob, run, _ in sorted(rows, key=lambda row: row[0].start_ms):
            group = groups[run.id]
            name = f"video-{len(group):06d}.mkv"
            if blob.relative_path != f"{run.id.hex}/{name}":
                raise ValueError("录像路径不符")
            group.append(
                (Video(name, blob.sha256, blob.size_bytes, seg.start_ms, seg.end_ms), blob)
            )
    index = await playback_index(db, sid)
    duration = check_timeline(index, events)
    for run in sealed:
        await asyncio.to_thread(check_run, root, run, groups[run.id])
    print("封存验收通过", len(sealed), "次", sum(map(len, groups.values())), "片", duration, "ms")
    return 0


async def main(sid: UUID) -> int:
    runtime = await RuntimeContext.build(Role.API)
    try:
        return await audit(runtime.database, runtime.settings.deployment.media_dir, sid)
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    try:
        raise SystemExit(asyncio.run(main(parser.parse_args().session)))
    except Exception as exc:
        print("封存核验失败", type(exc).__name__)
        raise SystemExit(1) from None
