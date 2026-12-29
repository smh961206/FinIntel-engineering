"""空闲期媒体复核。父进程独占工作区并复查录制，子进程不持有业务连接或录制锁。"""

import asyncio
import errno
import json
import os
import shutil
import signal
import sys
import time
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Any, Literal
from uuid import UUID

from finintel.db.models import MediaBlob, RecordingRun
from finintel.db.session import Database

from .flv_retry import require_idle

type Action = Literal["ts", "input", "archive", "completed"]
_INTERVAL = 1.0
_SOURCE = str(Path(__file__).resolve().parents[2])


def _preflight(root: Path, workspace: Path, needed: int) -> None:
    if (
        not workspace.is_absolute()
        or workspace.resolve(strict=True) != workspace
        or not workspace.is_dir()
        or root.resolve(strict=True) != root
        or workspace.is_relative_to(root)
        or root.is_relative_to(workspace)
    ):
        raise ValueError("深度核验必须使用独立工作目录")
    if shutil.disk_usage(workspace).free < needed + 5 * 1024**3:
        raise OSError(errno.ENOSPC, "深度核验工作空间不足")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError("缺少媒体核验工具")


async def probe(
    database: Database,
    root: Path,
    workspace: Path,
    run: RecordingRun,
    blobs: list[MediaBlob],
    record: dict[str, Any],
    action: Action,
) -> dict[str, Any]:
    """仅固定核验操作。录制保护、检查失败或调度器退出时终止自己的媒体进程组。"""
    await require_idle(database)
    size = run.process_info["input_capture"]["size"]
    if type(size) is not int or size <= 0:
        raise ValueError("封存输入长度异常")
    needed = (
        max(6 * size, sum(b.size_bytes for b in blobs) + 5 * size) if action != "archive" else 0
    )
    await asyncio.to_thread(_preflight, root, workspace, needed)
    info = run.process_info
    # 只传复核需要的字段，不传平台连接、日志、数据库配置或用户凭据。
    keys = (
        "start_ms",
        "last_end_ms",
        "input_capture",
        "input_elapsed_ms",
        "input_protocol",
        "manifest",
        "manifest_sha256",
        "media_gaps",
        "media_gap_validation",
        "audio_joins",
        "continuous",
        "audio_batches",
        "synthetic",
    )
    body = json.dumps(
        {
            "root": str(root),
            "owner": os.getpid(),
            "action": action,
            "run": str(run.id),
            "session": str(run.session_id),
            "fence": run.fence,
            "info": {k: info[k] for k in keys if k in info},
            "record": record,
            "videos": [[b.relative_path, b.sha256, b.size_bytes] for b in blobs],
        }
    ).encode()
    with TemporaryDirectory(prefix="probe-", dir=workspace) as temp:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-P",
            "-m",
            "finintel.recording.replica_probe",
            start_new_session=True,
            cwd=temp,
            env={
                "PATH": os.environ["PATH"],
                "PYTHONPATH": _SOURCE,
                "TMPDIR": temp,
                "HOME": temp,
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        job = asyncio.create_task(proc.communicate(body))
        try:
            while not job.done():
                if not (await asyncio.wait({job}, timeout=_INTERVAL))[0]:
                    async with asyncio.timeout(3):
                        await require_idle(database)
            raw, _ = job.result()
            await require_idle(database)
            if proc.returncode or not raw:
                raise ValueError("独立核验未完成，保留副本")
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("run") != str(run.id):
                raise ValueError("独立核验结果不属于本次运行")
            return result
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            await asyncio.gather(job, return_exceptions=True)
            await proc.wait()


def _inspect(request: dict[str, Any]) -> dict[str, Any]:
    from .access import media_directory
    from .archive_check import check_run
    from .reclaim import _native_files, _stamps, _verify_archive
    from .replicas import read_archive_manifest

    root = Path(request["root"])
    run = RecordingRun(
        id=UUID(request["run"]),
        session_id=UUID(request["session"]),
        fence=request["fence"],
        process_info=request["info"],
        state="STOPPED",
    )
    record = request["record"]
    action = request["action"]
    blobs = [MediaBlob(relative_path=p, sha256=h, size_bytes=n) for p, h, n in request["videos"]]
    folder = root / run.id.hex
    with media_directory(folder) as directory:
        _, videos, _ = read_archive_manifest(folder, run)
        before = _stamps(directory, videos)
        files: list[dict[str, Any]] = []
        comparison: dict[str, Any] = {}
        if action in ("ts", "input"):
            files, comparison, current = _native_files(
                root, run, blobs, record, action, lambda: None
            )
            if current != videos:
                raise ValueError("封存清单在核验中变化")
        elif action in ("archive", "completed"):
            plan = {"signature": {}, "phase": "ts", "envelopes": {str(run.id): record}}
            _verify_archive(folder, run, plan, None)
            if action == "completed":
                check_run(root, run, list(zip(videos, blobs, strict=True)), restored_from=record)
        else:
            raise ValueError("未知核验类型")
        if before != _stamps(directory, videos):
            raise ValueError("核验中归档变化")
    return {
        "run": str(run.id),
        "files": files,
        "comparison": comparison,
        "videos": [asdict(v) for v in videos],
        "stamps": before,
    }


def _watch_parent(owner: int) -> None:
    # 父进程异常退出后不会再检查录制门禁，跟随退出，不能遗留独立 FFmpeg。
    while os.getppid() == owner:
        time.sleep(0.5)
    if os.getsid(0) == os.getpid():
        os.killpg(os.getpid(), signal.SIGKILL)


def _guard_parent(owner: int) -> None:
    if os.getsid(0) != os.getpid() or os.getppid() != owner:
        raise SystemExit(2)
    # 沿用已核对的主进程标识，避免两次读取之间退出后误跟随收养进程。
    Thread(target=_watch_parent, args=(owner,), daemon=True).start()


if __name__ == "__main__":
    os.nice(10)
    request = json.load(sys.stdin)
    _guard_parent(request["owner"])
    json.dump(_inspect(request), sys.stdout)
