"""仅显式运行。与正式调度共用准入、媒体子进程和两阶段执行器。"""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from unittest.mock import patch

import pytest
from recording_long import _digest, _long_flv
from test_envelope_store import _database
from test_replica_scheduler import _assert_audit, _plan, _play, _record, _transcribe

from finintel.db.models import RecordingRun
from finintel.recording import replica_policy
from finintel.recording.envelope_store import restore
from finintel.recording.independent import NAME
from finintel.recording.input_journal import InputEvidence
from finintel.recording.replica_policy import Release
from finintel.recording.replica_scheduler import cycle


async def _run(temp: Path, seconds: int, kbps: int) -> None:
    media, work = temp / "media", temp / "work"
    media.mkdir()
    work.mkdir()
    database = _database()
    started = monotonic()
    release = Release(datetime.now(UTC), work, "isolated-long", m102_passed=True, reclaim=True)
    try:
        assert replica_policy.APPROVED is None
        source = temp / "synthetic.flv"
        _long_flv(source, seconds, kbps)
        print("合成输入", seconds, source.stat().st_size, flush=True)
        run = await _record(database, media, source=source, seconds=seconds)
        folder = media / run.id.hex
        sid = run.session_id
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        assert proof.size > 1024**3
        assert proof.digest == _digest(source)
        inputs = proof.paths(folder)
        videos = sorted(folder.glob("video-*.mkv"))
        spools = sorted(folder.glob("spool-*.ts"))
        assert len(inputs) >= 5
        assert len(videos) >= seconds // 60
        largest = max(p.stat().st_size for p in videos)
        if kbps == 15000:
            assert 64 * 1024**2 < largest <= 128 * 1024**2
        assert len(spools) >= seconds // 6
        keep = {p: _digest(p) for p in [*videos, folder / NAME, folder / "manifest.json"]}
        originals = {
            p: (_digest(p), p.stat().st_size, p.stat().st_blocks * 512) for p in (*inputs, *spools)
        }
        print(
            "关场",
            len(videos),
            len(spools),
            len(inputs),
            (folder / NAME).stat().st_size,
            "最大分片",
            largest,
            flush=True,
        )
        await _transcribe(database, media, run)
        snapshot = await _play(database, media, sid)
        print("转写及首中尾回放完成", round(monotonic() - started, 1), flush=True)
        states = []
        with patch.object(replica_policy, "APPROVED", release):
            for _ in range(10 + len(originals) // 64):
                current, state = await cycle(database, media, {})
                print("调度", state, round(monotonic() - started, 1), flush=True)
                assert current == sid
                if state == "ADVANCED":
                    continue
                states.append(state)
                if state == "TS_DONE":
                    assert not any(p.exists() for p in spools)
                    assert all(_digest(p) == originals[p][0] for p in inputs)
                elif state == "DONE":
                    break
                else:
                    assert state in ("TS_PLANNED", "INPUT_PLANNED")
        assert states == ["TS_PLANNED", "TS_DONE", "INPUT_PLANNED", "DONE"]
        assert not any(p.exists() for p in originals)
        assert not list(folder.glob(".reclaim-*"))
        assert all(_digest(p) == d for p, d in keep.items())
        assert await _play(database, media, sid) == snapshot
        plan = await _plan(database, sid)
        assert plan
        assert plan["released_bytes"] == sum(v[1] for v in originals.values())
        await _assert_audit(database, sid, plan)
        async with database.session() as db:
            finished = await db.get_one(RecordingRun, run.id)
        assert not list(work.iterdir())
        restore(folder, finished, finished.process_info["reclaimed_envelope"], work)
        assert all(_digest(work / p.name) == entry[0] for p, entry in originals.items())
        print(
            "逐件复原",
            len(originals),
            plan["released_by_kind"],
            "原文件分配字节",
            sum(v[2] for v in originals.values()),
            "耗时",
            round(monotonic() - started, 1),
            flush=True,
        )
    finally:
        await database.dispose()


@pytest.mark.integration
@pytest.mark.parametrize(("seconds", "kbps"), [(600, 15000), (10800, 800)], ids=["large", "hours"])
def test_scheduler_long(tmp_path: Path, seconds: int, kbps: int) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_run(tmp_path.resolve(), seconds, kbps))
