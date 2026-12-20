"""从已关闭并核验的原始输入派生录像，保留旧片及已公布 TS 前缀。"""

import os
import shutil
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from .flv_timeline import FlvTimeline
from .input_journal import InputEvidence, verify_input
from .lease import Ticket, Video
from .media_discontinuity import media_gap_evidence
from .rolling import RollingIndex, RollingPolicy, StoragePressure, sealed_digest, spool_gaps
from .session import Session

if TYPE_CHECKING:
    from .supervisor import Capture


def _check_replay_space(folder: Path, staging: Path, policy: RollingPolicy) -> None:
    policy.check(folder)
    files = [p for p in staging.iterdir() if p.is_file() and not p.is_symlink()]
    size = sum(p.stat().st_size for p in files)
    if size > policy.max_spool_bytes or (
        policy.max_output_bytes is not None
        and size
        + sum(p.stat().st_size for p in folder.iterdir() if p.is_file() and not p.is_symlink())
        > policy.max_output_bytes
    ):
        raise StoragePressure("原始直播恢复达到容量上限")


def recover_input(
    folder: Path,
    ticket: Ticket,
    session: Session,
    origin: int,
    index: RollingIndex,
    evidence: InputEvidence,
    policy: RollingPolicy,
    fds: tuple[int, ...],
) -> tuple["Capture", tuple[Video, ...], dict[str, object]]:
    from .supervisor import Capture, Segment, _output, verify_closed_videos

    source = verify_input(
        folder,
        run=str(ticket.run_id),
        session=str(ticket.session_id),
        fence=ticket.fence,
        evidence=evidence,
    )
    if shutil.disk_usage(folder).free < policy.reserve_bytes + evidence.size:
        raise StoragePressure("原始直播恢复空间不足")
    with TemporaryDirectory(prefix=".capture-replay-", dir=folder) as temp:
        staging = Path(temp)
        input_url = str(source)
        protocols = "file"
        if evidence.media_format == "flv":
            # 与在线派生共用确定性时间戳修整。原始分卷及已有录像不可写。
            normalized = staging / "derived-input.flv"
            timeline = FlvTimeline(repair=True)
            size = 0
            with normalized.open("xb") as out:
                for path in evidence.paths(folder):
                    with path.open("rb") as stream:
                        while chunk := stream.read(128 * 1024):
                            out.write(timeline.feed(chunk))
                            size += len(chunk)
                            if size % (8 * 1024**2) < len(chunk):
                                _check_replay_space(folder, staging, policy)
                out.write(timeline.finish())
            _check_replay_space(folder, staging, policy)
            input_url = str(normalized)
        elif evidence.parts:
            # 仅由已验证的本地分卷路径生成拼接清单，不允许网络或任意清单内容。
            paths = evidence.paths(folder)
            if any("\n" in str(p) or "\r" in str(p) for p in paths):
                raise ValueError("原始直播分卷路径不符")
            listing = staging / "input.parts"
            listing.write_text("".join(f"file:{path}\n" for path in paths))
            input_url = f"concatf:{listing}"
            protocols = "file,concatf"
        process = subprocess.Popen(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-threads",
                "1",
                "-fflags",
                "+discardcorrupt",
                "-protocol_whitelist",
                protocols,
                "-f",
                evidence.media_format,
                "-i",
                input_url,
                "-map_metadata",
                "-1",
                "-fflags",
                "+bitexact",
                "-segment_format_options",
                "fflags=+bitexact",
                *_output("video", "mkv", 60, resilient=True),
            ],
            cwd=staging,
            pass_fds=fds,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + max(90, min(1800, 60 + evidence.size / 1000000))
        try:
            while True:
                try:
                    code = process.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    _check_replay_space(folder, staging, policy)
                    if time.monotonic() >= deadline:
                        raise ValueError("原始直播恢复超时") from None
            if code:
                raise ValueError("原始直播恢复转封装失败")
            _check_replay_space(folder, staging, policy)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        replay, _ = verify_closed_videos(staging, origin)
        prefix = tuple(index.closed_videos)
        if len(replay) < len(prefix):
            raise ValueError("恢复录像短于已公布录像")
        for old, derived in zip(prefix, replay, strict=False):
            path = folder / old.name
            if (
                (old.start_ms, old.end_ms) != (derived.start_ms, derived.end_ms)
                or sealed_digest(path) != old.digest
                or path.stat().st_size != old.size
            ):
                raise ValueError("恢复录像与已公布前缀不一致")
        recovered = []
        for i, item in enumerate(replay[len(prefix) :], start=len(prefix)):
            name = f"recovered-tail-{i:06d}.mkv"
            path = folder / name
            # 已有文件只允许验证同一结果，绝不覆盖旧媒体。
            if path.exists() or path.is_symlink():
                if sealed_digest(path) != item.digest or path.stat().st_size != item.size:
                    raise ValueError("已有原始输入恢复片冲突")
            else:
                os.link(staging / item.name, path)
            recovered.append(Video(name, item.digest, item.size, item.start_ms, item.end_ms))
        fd = os.open(folder, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    # 核验后再次确认原始输入与关闭清单，源文件不得在派生时改变。
    verify_input(
        folder,
        run=str(ticket.run_id),
        session=str(ticket.session_id),
        fence=ticket.fence,
        evidence=evidence,
    )
    videos = (*prefix, *recovered)
    if not videos:
        raise ValueError("原始直播未恢复出可用录像")
    spools = tuple(
        Segment(folder / name, left, right) for name, left, right, _ in index.pieces
    ) + tuple(
        Segment(folder / f"spool-{i:06d}.ts", left, right)
        for i, (left, right, _, _) in enumerate(index.pending, len(index.pieces))
    )
    spool_records = [(p.path.name, p.start_ms, p.end_ms, p.path.stat().st_size) for p in spools]
    spool_digests = [sealed_digest(p.path) for p in spools]
    index.verify(spool_records, spool_digests)
    gaps = []
    for video in videos:
        session, gap = session.media(ticket.run_no, video.start_ms, video.end_ms, precision="PTS")
        if gap:
            gaps.append(gap)
    manifest: dict[str, object] = {
        "session": str(ticket.session_id),
        "run": str(ticket.run_id),
        "fence": ticket.fence,
        "videos": [asdict(video) for video in videos],
        "segments": [[v.name, v.start_ms, v.end_ms, v.size] for v in videos]
        + [list(row) for row in spool_records],
        "spool_sha256": spool_digests,
        "spool_gaps": spool_gaps(spool_records, origin),
        "spool_validation": {
            "state": "PARTIAL",
            "reason": "SPOOL_EVIDENCE",
            "verified_count": len(spools),
        },
        "raw_recovery": {
            "input": evidence.metadata(),
            "videos": [asdict(item) for item in recovered],
        },
    }
    if ticket.trial:
        gaps.extend(media_gap_evidence(folder, videos, origin, manifest))
    return (
        Capture(
            ticket.run_id,
            session.disconnected(ticket.run_no),
            tuple(Segment(folder / video.name, video.start_ms, video.end_ms) for video in videos),
            spools,
            tuple(gaps),
        ),
        videos,
        manifest,
    )
