"""合成录制 MKV 只读检查。不取得录制锁，不推断恢复位置。"""

import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, text

from finintel.db.models import RecordingLease, RecordingRun
from finintel.db.session import Database

from .retirement import recording_is_retired

type Status = Literal[
    "MATCH", "PENDING", "NO_DIGEST", "MISSING", "CORRUPT", "UNSAFE", "UNREADABLE", "LIMIT"
]
type DecodeStatus = Literal["NOT_RUN", "DECODED", "FAILED", "TIMEOUT", "UNAVAILABLE", "LIMIT"]
type SeekStatus = Literal[
    "NOT_RUN", "FOUND", "NO_FRAME", "FAILED", "TIMEOUT", "UNAVAILABLE", "LIMIT"
]
_DECODE_BYTES = 64 * 1024**2
_PER_CLIP_SECONDS = 15.0
_RUN_SECONDS = 60.0
_MANIFEST = "manifest.json"
_VIDEO = re.compile(r"video-[0-9]{6}\.mkv")
_CAP = 4096


class Finding(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    status: Status
    expected_size: int | None = None
    actual_size: int | None = None
    decode: DecodeStatus = "NOT_RUN"
    seek: SeekStatus = "NOT_RUN"
    seek_ms: int | None = None

    def review_hint(self) -> str | None:
        """只给出复核建议。检查通过也不能据此自动补登或清理。"""
        if self.status == "CORRUPT":
            return "保留原件并核对可信清单和备份，禁止用当前文件覆盖已登记摘要。"
        if self.status == "NO_DIGEST":
            return "缺少可信摘要，保留原件并查找已提交的清单，不推算尾片时长。"
        if self.status == "MISSING":
            return "核对媒体卷挂载及备份，不创建空文件。"
        if self.status == "UNSAFE":
            return "检查文件类型和链接，暂停读取该路径。"
        if self.status == "PENDING":
            return "核对录制租约及封存进度，待写入结束后复查。"
        if self.status == "UNREADABLE":
            return "检查媒体卷可读性及权限。"
        if "LIMIT" in (self.status, self.decode, self.seek):
            return "检查超过资源上限，保留原件并分段复核。"
        if "UNAVAILABLE" in (self.decode, self.seek):
            return "核对本机 FFmpeg 是否可用。"
        if "TIMEOUT" in (self.decode, self.seek):
            return "检查超时，待资源充足后复查。"
        if self.seek == "NO_FRAME":
            return "目标偏移没有可验证的视频帧，核对片内时间范围。"
        if "FAILED" in (self.decode, self.seek):
            return "摘要一致但媒体检查失败，请在副本上核对音视频轨。"
        return None


class TailDiagnostics(BaseModel):
    model_config = ConfigDict(frozen=True)
    run_id: UUID
    state: str
    findings: tuple[Finding, ...]

    @property
    def review_actions(self) -> dict[str, str]:
        actions = {f.name: hint for f in self.findings if (hint := f.review_hint())}
        if self.state != "RECONNECT_WAIT" or not self.findings:
            actions.setdefault("run", "核对运行状态和已封存范围，不按目录中的尾片推进恢复点。")
        return actions

    @property
    def needs_review(self) -> bool:
        return bool(self.review_actions)


@contextmanager
def _folder(path: Path) -> Iterator[int]:
    # 按目录描述符逐级打开，不先 resolve，也不在检查后重新按完整路径打开。
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[1:] if path.anchor else path.parts:
            if part == "..":
                raise NotADirectoryError
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _ffmpeg(
    raw: bytearray, deadline: float, output: list[str], *, sample: bool
) -> bytes | Literal["FAILED", "LIMIT", "TIMEOUT", "UNAVAILABLE"]:
    """仅解码已验证的快照，抽检最多输出一个灰度像素。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return "LIMIT"
    try:
        process = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-err_detect",
                "explode",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "matroska",
                "-threads",
                "1",
                "-i",
                "pipe:0",
                "-map",
                "0:v:0",
                "-threads",
                "1",
                *output,
                "pipe:1",
            ],
            env={"PATH": os.environ.get("PATH", os.defpath)},
            input=raw,
            stdout=subprocess.PIPE if sample else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=min(_PER_CLIP_SECONDS, remaining),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    except OSError:
        return "UNAVAILABLE"
    return (process.stdout or b"") if process.returncode == 0 else "FAILED"


def _decode(raw: bytearray, deadline: float) -> DecodeStatus:
    result = _ffmpeg(
        raw,
        deadline,
        ["-map", "0:a:0", "-abort_on", "empty_output_stream", "-f", "null"],
        sample=False,
    )
    return "DECODED" if isinstance(result, bytes) else result


def _seek(raw: bytearray, deadline: float, milliseconds: int) -> SeekStatus:
    # 首个视频帧为零点，按真实 PTS 筛选，不按帧率估算，也不复制末帧。
    result = _ffmpeg(
        raw,
        deadline,
        [
            "-vf",
            f"setpts=PTS-STARTPTS,settb=AVTB,trim=start={milliseconds}ms,scale=1:1",
            "-fps_mode",
            "passthrough",
            "-frames:v",
            "1",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
        ],
        sample=True,
    )
    if not isinstance(result, bytes):
        return result
    return "FOUND" if result else "NO_FRAME"


def _inspect(
    folder: int,
    name: str,
    digest: str | None,
    size: int | None = None,
    *,
    deadline: float | None = None,
    seek_ms: int | None = None,
) -> tuple[Finding, bytes]:
    def result(status: Status, actual: int | None = None) -> tuple[Finding, bytes]:
        return Finding(name=name, status=status, expected_size=size, actual_size=actual), b""

    if name != _MANIFEST and not _VIDEO.fullmatch(name):
        raise ValueError("非规范文件名")
    try:
        before = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return result("UNSAFE")
        if not digest:
            return result("NO_DIGEST", before.st_size)
        if size is not None and size != before.st_size:
            return result("CORRUPT", before.st_size)
        limit = 4 * 1024**2 if name == _MANIFEST else 512 * 1024**2
        if before.st_size > limit:
            return result("LIMIT", before.st_size)
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
        with os.fdopen(fd, "rb") as stream:
            if not os.path.samestat(before, os.fstat(fd)):
                return result("PENDING")
            sha = hashlib.sha256()
            buffer_video = deadline is not None and before.st_size <= _DECODE_BYTES
            raw = bytearray()
            remaining = before.st_size
            while remaining:
                chunk = stream.read(min(remaining, 1024**2))
                if not chunk:
                    return result("PENDING")
                sha.update(chunk)
                remaining -= len(chunk)
                if name == _MANIFEST or buffer_video:
                    raw.extend(chunk)
            after = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                return result("PENDING")
            if sha.hexdigest() != digest:
                return result("CORRUPT", before.st_size)
            match = result("MATCH", before.st_size)[0]
            if deadline is None:
                return match, bytes(raw)
            if seek_ms is None:
                match = match.model_copy(
                    update={"decode": _decode(raw, deadline) if buffer_video else "LIMIT"}
                )
            else:
                seek = _seek(raw, deadline, seek_ms) if buffer_video else "LIMIT"
                match = match.model_copy(update={"seek": seek, "seek_ms": seek_ms})
            final = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if not os.path.samestat(before, final) or before.st_ctime_ns != final.st_ctime_ns:
                return result("PENDING")
            return match, b""
    except FileNotFoundError:
        return result("MISSING")
    except OSError:
        return result("UNREADABLE")


def _videos(items: Any) -> dict[str, tuple[str | None, int]]:
    if not isinstance(items, list) or len(items) > _CAP:
        raise ValueError
    expected = {}
    for i, item in enumerate(items):
        name = f"video-{i:06d}.mkv"
        digest = item.get("digest")
        size = item["size"]
        if item["name"] != name or type(size) is not int or size <= 0:
            raise ValueError
        if digest is not None and not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError
        expected[name] = (digest, size)
    return expected


def _scan(
    folder: int, run: RecordingRun, deadline: float | None, stop: Event, seek_ms: int | None
) -> Iterator[Finding]:
    names = set()
    with os.scandir(folder) as entries:
        for index, item in enumerate(entries):
            if index >= _CAP:
                yield Finding(name="run", status="LIMIT")
                return
            if _VIDEO.fullmatch(item.name) or item.name == _MANIFEST:
                names.add(item.name)
    info = run.process_info
    expected = _videos(
        info.get("sealed_videos", []) + info.get("video_backfill", {}).get("videos", [])
    )
    final = info.get("manifest") == _MANIFEST
    digest = info.get("manifest_sha256") if final else info.get("pending_final_sha256")
    if final or digest or _MANIFEST in names:
        names.discard(_MANIFEST)
        finding, raw = _inspect(folder, _MANIFEST, digest)
        if finding.status == "MATCH":
            data = json.loads(raw)
            videos = _videos(data["videos"])
            if (
                not videos
                or (data["run"], data["session"], data["fence"])
                != (str(run.id), str(run.session_id), run.fence)
                or not expected.items() <= videos.items()
            ):
                raise ValueError
            expected = videos
        yield finding
    for name in sorted(names.union(expected)):
        if stop.is_set() or (deadline is not None and time.monotonic() >= deadline):
            yield Finding(name="run", status="LIMIT")
            return
        sha, size = expected.get(name, (None, None))
        yield _inspect(folder, name, sha, size, deadline=deadline, seek_ms=seek_ms)[0]
    if not expected and not names:
        yield Finding(name="run", status="NO_DIGEST")
    if run.ended_at is None or info.get("tail_unverified"):
        yield Finding(name="run", status="PENDING")


def _diagnose(
    root: Path,
    run: RecordingRun,
    *,
    decode: bool = False,
    seek_ms: int | None = None,
    stop: Event | None = None,
) -> tuple[Finding, ...]:
    status: Status
    if seek_ms is not None and (
        decode or type(seek_ms) is not int or not 0 <= seek_ms <= 2**31 - 1
    ):
        raise ValueError("抽检毫秒偏移无效或同时启用了完整解码")
    deadline = time.monotonic() + _RUN_SECONDS if decode or seek_ms is not None else None
    try:
        with _folder(root / run.id.hex) as folder:
            return tuple(_scan(folder, run, deadline, stop or Event(), seek_ms))
    except FileNotFoundError:
        status = "MISSING"
    except NotADirectoryError:
        status = "UNSAFE"
    except OSError:
        status = "UNREADABLE"
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        status = "CORRUPT"
    return (Finding(name="run", status=status),)


async def diagnose_tail(
    database: Database,
    root: Path,
    run_id: UUID,
    *,
    decode: bool = False,
    seek_ms: int | None = None,
) -> TailDiagnostics:
    async with database.session() as db, db.begin():
        await db.execute(text("SET TRANSACTION READ ONLY"))
        run = await db.get(RecordingRun, run_id)
        if not run or run.process_info.get("synthetic") is not True:
            raise ValueError("没有可检查的合成录制")
        if run.ended_at and await recording_is_retired(db, run_id):
            raise ValueError("已删除的录制不能检查尾片")
        active = run.ended_at is None and await db.scalar(
            select(RecordingLease.id).where(
                RecordingLease.session_id == run.session_id,
                RecordingLease.expires_at > func.clock_timestamp(),
            )
        )
    findings: tuple[Finding, ...]
    if active:
        findings = (Finding(name="run", status="PENDING"),)
    else:
        stop = Event()
        work = asyncio.create_task(
            asyncio.to_thread(_diagnose, root, run, decode=decode, seek_ms=seek_ms, stop=stop)
        )
        try:
            findings = await asyncio.shield(work)
        except asyncio.CancelledError:
            stop.set()
            await work
            raise
    return TailDiagnostics(run_id=run.id, state=run.state, findings=findings)
