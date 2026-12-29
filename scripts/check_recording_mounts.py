"""M1-05。仅合成样本和断网、无凭据的临时容器。运行前在主线复查录制保护。"""

import asyncio
import json
import os
import select
import shutil
import subprocess
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from finintel.db.models import RecordingRun
from finintel.recording.independent import NAME, prepare
from finintel.recording.lease import Ticket
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream
from test_input_recovery import Store, _sample

ROOT = Path(__file__).resolve().parents[1]
READER = "finintel-backend:linux-arm64"
MEDIA = "finintel-collector:adr145-continuity"
LOCK = """
from pathlib import Path
from finintel.recording.access import media_directory
folder = Path('/bundle')
"""
READ = (
    LOCK
    + """
import signal, sys
signal.alarm(55)
with media_directory(folder):
    print('LOCKED', flush=True)
    sys.stdin.readline()
"""
)
WRITE = (
    LOCK
    + """
try:
    with media_directory(folder, exclusive=True):
        print('EXCLUSIVE')
except BlockingIOError:
    print('BUSY')
"""
)
RESTORE = """
from pathlib import Path
import sys, json, subprocess
from finintel.recording.independent import Seal, rebuild
print(subprocess.check_output(['ffmpeg', '-version'], text=True).splitlines()[0], flush=True)
rebuild(Path('/bundle'), Seal(**json.loads(sys.stdin.read())), Path('/output'))
"""


def command(bundle: Path, image: str, code: str, *, dest: Path | None = None) -> list[str]:
    return [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--tmpfs",
        "/tmp:size=64m",
        "-v",
        f"{ROOT}/backend/src:/app/src:ro",
        "-v",
        f"{bundle}:/bundle:ro",
        *(["-v", f"{dest}:/output"] if dest else []),
        "-e",
        "PYTHONPATH=/app/src",
        "--entrypoint",
        "python",
        image,
        "-B",
        "-c",
        code,
    ]


def check_locks(bundle: Path) -> None:
    contender = command(bundle, MEDIA, WRITE)
    with subprocess.Popen(
        command(bundle, READER, READ), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as holder:
        assert holder.stdout
        try:
            assert select.select([holder.stdout], [], [], 25)[0]
            assert holder.stdout.readline().strip() == "LOCKED"
            assert subprocess.check_output(contender, text=True, timeout=25).strip() == "BUSY"
            assert holder.poll() is None
        finally:
            holder.communicate(input="release\n", timeout=15)
        assert holder.returncode == 0
    assert subprocess.check_output(contender, text=True, timeout=25).strip() == "EXCLUSIVE"
    print("两个容器共享只读目录，读取中排他失败，释放后成功", flush=True)


async def capture(root: Path, sample: bytes) -> RecordingRun:
    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(sample), 32768):
            yield sample[start : start + 32768]

    async def ready(ticket: Ticket) -> None:
        return None

    store = Store()
    session = Session(uuid4(), datetime.now(UTC))
    result = await RecorderSupervisor(root, store).capture(
        session, uuid4(), TrialStream(chunks(), continuous=True), start_ms=0, before_start=ready
    )
    assert store.terminal == "STOPPED"
    assert store.info.pop("pending_final_sha256") == store.info["manifest_sha256"]
    return RecordingRun(
        id=result.run_id,
        session_id=session.session_id,
        run_no=1,
        fence=store.ticket.fence,
        state=store.terminal,
        process_info=store.info,
    )


def main() -> None:
    if not __debug__ or not os.getenv("DOCKER_HOST", "unix://").startswith("unix://"):
        raise RuntimeError("仅允许本机 Docker 和启用断言的 Python")
    context = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    )
    if not context.startswith("unix://"):
        raise RuntimeError("仅允许本机 Docker")
    with TemporaryDirectory(dir="/private/tmp") as temp:
        root = Path(temp).resolve()
        bundle, output = root / "bundle", root / "output"
        bundle.mkdir()
        output.mkdir()
        run = asyncio.run(capture(root, _sample(15, "flv", b_frames=True)))
        folder = root / run.id.hex
        seal = prepare(folder, run, bundle)
        expected = [folder / "capture-input.flv", *folder.glob("spool-*.ts")]
        assert len(expected) > 1
        check_locks(bundle)
        print(
            subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0], flush=True
        )
        subprocess.run(
            command(bundle, MEDIA, RESTORE, dest=output),
            input=json.dumps(asdict(seal)),
            text=True,
            check=True,
            timeout=90,
        )
        assert all((output / p.name).read_bytes() == p.read_bytes() for p in expected)
        print("跨版本逐字节还原 FLV 及 TS", len(expected), "份", flush=True)
        shutil.copyfile(bundle / NAME, folder / NAME)
        test = (ROOT / "scripts/check_replica_volume.py").read_text()
        subprocess.run(
            command(folder, "finintel-playback-api:adr145-continuity", test),
            check=True,
            timeout=45,
        )


if __name__ == "__main__":
    main()
