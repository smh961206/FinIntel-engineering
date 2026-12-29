"""显式运行的长场专项，避免默认回归写入 GiB 级合成样本。"""

import asyncio
import hashlib
import os
import subprocess
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from time import monotonic
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import func, select
from test_envelope_store import _database, _finish_asr, _sample_run

from finintel.db.models import LiveSession, RecordingRun, Setting
from finintel.db.session import Database
from finintel.recording import envelope_store as envelopes
from finintel.recording import equivalence
from finintel.recording.independent import NAME
from finintel.recording.input_journal import InputEvidence
from finintel.recording.reclaim import _evidence_key, drain_isolated
from finintel.recording.reclaim_status import PLAN_PREFIX

pytestmark = pytest.mark.integration


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _long_flv(path: Path, seconds: int, kbps: int) -> None:
    # 固定码率及 B 帧，跨越四个完整的 256 MiB 分卷。全程单线程，无平台请求。
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-n",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=25:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=sample_rate=44100:duration={seconds}",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-preset",
            "ultrafast",
            "-g",
            "50",
            "-bf",
            "2",
            "-sc_threshold",
            "0",
            "-b:v",
            f"{kbps}k",
            "-minrate",
            f"{kbps}k",
            "-maxrate",
            f"{kbps}k",
            "-bufsize",
            f"{kbps * 2}k",
            "-x264-params",
            "nal-hrd=cbr:force-cfr=1",
            "-c:a",
            "aac",
            "-f",
            "flv",
            str(path),
        ],
        check=True,
        timeout=max(240, seconds // 6),
    )
    assert path.stat().st_size > 1024**3


async def _exercise(database: Database, root: Path, seconds: int, kbps: int) -> None:
    started = monotonic()
    assert await envelopes.sweep(database, root) is None
    source = root / "fixture.flv"
    _long_flv(source, seconds, kbps)
    print("合成长场", source.stat().st_size, flush=True)
    run = await _sample_run(database, root, source=source)
    sid = run.session_id
    folder = root / run.id.hex
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    assert proof.digest == _digest(source)
    assert proof.size == source.stat().st_size
    inputs = proof.paths(folder)
    videos = sorted(folder.glob("video-*.mkv"))
    spools = sorted(folder.glob("spool-*.ts"))
    assert len(inputs) >= 5
    assert len(videos) >= seconds // 60
    assert len(spools) >= seconds // 6
    originals = {p: (_digest(p), p.stat().st_size) for p in (*videos, *spools, *inputs)}
    print("关场", len(videos), len(spools), len(inputs), flush=True)
    assert await envelopes.sweep(database, root) == run.id
    size = (folder / NAME).stat().st_size
    assert 0 < size < 32 * 1024**2
    async with database.session() as db:
        live = await db.get_one(LiveSession, sid)
        review = await envelopes.retention_review(db, live, [run], has_gaps=False)
        assert review["各轮"] == [{"运行": 1, "封装登记": "READY"}]
        assert not any("超" in reason for reason in review["保留原因"])
        assert review["真实回收"] == "关闭"
    assert all(p.exists() for p in originals)
    print("封装", size, "字节", flush=True)
    await _finish_asr(database, run)
    packets = equivalence._packets
    measured = 0

    def measure(path: Path, container: str, **kwargs: Any) -> Generator[str]:
        nonlocal measured
        with closing(packets(path, container, **kwargs)) as lines:
            for line in lines:
                if container == "flv":
                    measured += len(line) + 1
                yield line

    with patch.object(equivalence, "_packets", measure):
        assert await drain_isolated(database, root, steps=1) == {sid: "TS_PLANNED"}
    async with database.session() as db:
        sizes: dict[str, int] = dict(
            (
                await db.execute(
                    select(Setting.key, func.pg_column_size(Setting.value)).where(
                        Setting.key.in_([PLAN_PREFIX + str(sid), _evidence_key(sid, "ts")])
                    )
                )
            ).all()
        )
    checkpoint = sizes[PLAN_PREFIX + str(sid)]
    frozen = sizes[_evidence_key(sid, "ts")]
    assert checkpoint < frozen
    print("阶段凭据及检查点", frozen, checkpoint, "字节", flush=True)
    latest = await drain_isolated(database, root, steps=5 * (len(inputs) + len(spools)))
    assert latest == {sid: "DONE"}
    print("原始 FLV 逐包清单", measured, "字节", flush=True)
    if seconds == 10800:
        assert measured > 64 * 1024**2
    assert not list(folder.glob(".reclaim-*"))
    assert all(not p.exists() for p in (*inputs, *spools))
    assert all(_digest(p) == originals[p][0] for p in videos)
    async with database.session() as db:
        current = await db.get_one(RecordingRun, run.id)
        plan = (
            await db.execute(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
    counts = plan["released_by_kind"]
    assert counts == {
        kind: {"files": len(files), "bytes": sum(originals[p][1] for p in files)}
        for kind, files in (("input", inputs), ("ts", spools))
    }
    print("隔离核销", counts, flush=True)
    destination = root / "restored"
    destination.mkdir()
    await asyncio.to_thread(
        envelopes.restore, folder, current, current.process_info["reclaimed_envelope"], destination
    )
    for path in (*inputs, *spools):
        assert _digest(destination / path.name) == originals[path][0]
    print("独立还原完成", round(monotonic() - started, 1), "秒", flush=True)


@pytest.mark.parametrize(
    ("seconds", "kbps"),
    [pytest.param(600, 15000, id="large"), pytest.param(10800, 800, id="hours")],
)
def test_long_recording(tmp_path: Path, seconds: int, kbps: int) -> None:
    root = tmp_path.resolve()
    assert root.is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")

    async def execute() -> None:
        database = _database()
        try:
            await _exercise(database, root, seconds, kbps)
        finally:
            await database.dispose()

    asyncio.run(execute())
