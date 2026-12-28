"""仅临时 PG 和合成 FLV。进程崩溃后由另一连接校验持久凭据。"""

import asyncio
import hashlib
import json
import multiprocessing
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from live_fixture import create_live
from sqlalchemy import select

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording import envelope_store as envelopes
from finintel.recording.archive_check import check_run
from finintel.recording.cleanup_preview import cleanup_preview
from finintel.recording.independent import NAME
from finintel.recording.input_journal import InputEvidence, InputJournal
from finintel.recording.lease import Ticket, Video
from finintel.recording.reclaim import advance, prepare, prepare_native
from finintel.recording.reclaim_status import ENVELOPE_PREFIX, PLAN_PREFIX
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream
from test_input_recovery import Store, _sample

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _database() -> Database:
    return Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))


async def _sample_run(database: Database, root: Path) -> RecordingRun:
    creator, content, sid = await create_live(database)
    sample = _sample(12, "flv", b_frames=True)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(sample), 32768):
            yield sample[start : start + 32768]

    async def ready(ticket: Ticket) -> None:
        return None

    store = Store()
    start = datetime.now(UTC)
    result = await RecorderSupervisor(root, store).capture(
        Session(sid, start),
        creator,
        TrialStream(chunks(), continuous=True),
        start_ms=0,
        before_start=ready,
    )
    rid = result.run_id
    assert store.info.pop("pending_final_sha256") == store.info["manifest_sha256"]
    assert store.terminal == "STOPPED"
    store.info.pop("videos")
    now = datetime.now(UTC)
    run = RecordingRun(
        id=rid,
        session_id=sid,
        run_no=1,
        fence=store.ticket.fence,
        state=store.terminal,
        started_at=start,
        ended_at=now,
        process_info={**store.info, "input_protocol": "FLV"},
    )
    manifest = json.loads((root / rid.hex / "manifest.json").read_bytes())
    async with database.session_factory.begin() as db:
        live = await db.get_one(LiveSession, sid)
        live.state, live.ended_at, live.platform_state = "CLOSED", now, "OFFLINE"
        db.add(run)
        for i, item in enumerate(manifest["videos"]):
            video = Video(**item)
            blob = MediaBlob(
                sha256=video.digest,
                relative_path=rid.hex + "/" + video.name,
                size_bytes=video.size,
                mime_type="video/x-matroska",
                state="ready",
                sealed_at=now,
            )
            db.add(blob)
            await db.flush()
            artifact = MediaArtifact(
                content_id=content, blob_id=blob.id, kind="video", retention_class="seven_days"
            )
            db.add(artifact)
            await db.flush()
            db.add(
                MediaSegment(
                    run_id=rid,
                    artifact_id=artifact.id,
                    track="video",
                    sequence_no=i,
                    start_ms=video.start_ms,
                    end_ms=video.end_ms,
                    precision="PTS",
                )
            )
    return run


def _exit(root: Path, rid: UUID, published: bool) -> None:
    publish = envelopes._publish

    def crash(folder: Path, blob: bytes) -> None:
        assert folder.parent == root
        if published:
            publish(folder, blob)
        os._exit(73)

    with patch.object(envelopes, "_publish", crash):
        asyncio.run(envelopes.persist(_database(), root, rid))


async def _exercise(root: Path, database: Database) -> None:
    assert await envelopes.sweep(database, root) is None
    with patch(
        "finintel.recording.continuous_processor.InputJournal",
        partial(InputJournal, part_bytes=65537),
    ):
        run = await _sample_run(database, root)
    rid = run.id
    folder = root / rid.hex
    path = folder / NAME

    async def credential() -> dict[str, Any]:
        async with database.session() as db:
            return (
                await db.execute(
                    select(Setting.value).where(Setting.key == ENVELOPE_PREFIX + str(rid))
                )
            ).scalar_one()

    _, _, other = await create_live(database)
    assert await envelopes.sweep(database, root) is None
    with pytest.raises(InterruptedError):
        await envelopes.persist(database, root, rid)
    assert not path.exists()
    async with database.session_factory.begin() as db:
        live = await db.get_one(LiveSession, other)
        live.state, live.ended_at, live.platform_state = "CLOSED", datetime.now(UTC), "OFFLINE"

    for published in (False, True):
        child = multiprocessing.get_context("spawn").Process(
            target=_exit, args=(root, rid, published)
        )
        child.start()
        try:
            await asyncio.to_thread(child.join, 30)
            assert child.exitcode == 73
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()
        assert path.exists() is published
        assert (await credential())["state"] == "PENDING"
    with patch.object(envelopes, "encode", side_effect=AssertionError("已落盘无需重读原件")):
        assert await envelopes.sweep(database, root) == rid
    assert await envelopes.persist(database, root, rid) == "READY"
    record = await credential()
    assert record["state"] == "READY"
    with pytest.raises(ValueError, match="合成样本"):
        await prepare(database, root, run.session_id)
    for phase in ("ts", "input"):
        with pytest.raises(ValueError, match="合成样本"):
            await prepare_native(database, root, run.session_id, phase=phase)
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert await envelopes.persist(database, root, rid) == "BLOCKED"
    assert path.read_bytes() != raw
    assert any("封装" in b for b in (await cleanup_preview(database, root, run.session_id)).blocks)
    output = root / "output"
    output.mkdir()
    with pytest.raises(ValueError, match="尚未就绪"):
        envelopes.restore(folder, run, await credential(), output)
    with pytest.raises(ValueError, match="摘要"):
        envelopes.restore(folder, run, record, output)
    path.rename(root / "damaged")
    assert await envelopes.persist(database, root, rid) == "BLOCKED"
    path.write_bytes(raw)
    assert await envelopes.persist(database, root, rid) == "READY"
    with pytest.raises(ValueError, match="归属"):
        envelopes.restore(
            folder, run, {**record, "seal": {**record["seal"], "fence": run.fence + 1}}, output
        )
    clip = folder / "video-000000.mkv"
    original = clip.read_bytes()
    clip.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    with pytest.raises(ValueError, match="摘要"):
        envelopes.restore(folder, run, record, output)
    assert not list(output.iterdir())
    clip.write_bytes(original)
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    moved = root / "moved"
    moved.mkdir()
    for item in (*proof.paths(folder), *folder.glob("spool-*.ts"), folder / "manifest.json"):
        item.rename(moved / item.name)
    await asyncio.to_thread(envelopes.restore, folder, run, await credential(), output)
    expected = {p.name: p.read_bytes() for p in moved.iterdir() if p.name != "manifest.json"}
    assert {p.name: p.read_bytes() for p in output.iterdir()} == expected
    async with database.session() as db:
        assert not await db.scalar(
            select(Setting.id).where(Setting.key == PLAN_PREFIX + str(run.session_id))
        )
        ops = list(await db.scalars(select(AuditLog.operation).where(AuditLog.object_id == rid)))
        assert sorted(ops) == [
            "recording.envelope." + s for s in ("blocked", "pending", "ready", "ready")
        ]

    for item in moved.iterdir():
        item.rename(folder / item.name)
    await _two_phases(database, root, run, expected)


async def _two_phases(
    database: Database, root: Path, run: RecordingRun, expected: dict[str, bytes]
) -> None:
    # 只在临时库对本测试生成的样本构造任务、转写完成和合成标识。
    sid = run.session_id
    folder = root / run.id.hex
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    parts = list(proof.paths(folder))
    assert len(parts) > 1
    now = datetime.now(UTC)
    async with database.session_factory.begin() as db:
        current = await db.get_one(RecordingRun, run.id)
        current.process_info = {
            **current.process_info,
            "synthetic": True,
            "audio_dispatch_complete": True,
            "audio_dispatch_sha256": current.process_info["manifest_sha256"],
        }
        live = await db.get_one(LiveSession, sid)
        task = Task(
            kind="live_segment.asr",
            content_id=live.content_id,
            state="SUCCESS",
            idempotency_key=str(sid),
        )
        audio = MediaBlob(
            sha256=hashlib.sha256(sid.bytes).hexdigest(),
            relative_path=run.id.hex + "/audio.wav",
            size_bytes=100,
            mime_type="audio/wav",
            state="ready",
            sealed_at=now,
        )
        db.add_all([task, audio])
        await db.flush()
        artifact = MediaArtifact(
            content_id=live.content_id, blob_id=audio.id, kind="audio", retention_class="seven_days"
        )
        db.add(artifact)
        await db.flush()
        db.add(MediaHold(artifact_id=artifact.id, task_id=task.id, reason="asr", released_at=now))
        db.add(
            MediaSegment(
                run_id=run.id,
                artifact_id=artifact.id,
                track="audio",
                sequence_no=0,
                start_ms=0,
                end_ms=run.process_info["last_end_ms"],
                precision="PTS",
            )
        )
    with pytest.raises(ValueError, match="先核销 TS"):
        await prepare_native(database, root, sid, phase="input")
    with pytest.raises(ValueError, match="分阶段"):
        await prepare(database, root, sid, include_input=True)
    ts_size = await prepare_native(database, root, sid, phase="ts")
    assert ts_size == sum(len(v) for k, v in expected.items() if k.startswith("spool-"))
    with pytest.raises(ValueError, match="先核销 TS"):
        await prepare_native(database, root, sid, phase="input")
    for _ in range(2 * len(expected)):
        if await advance(database, root, sid):
            break
    assert await advance(database, root, sid)
    assert not list(folder.glob("spool-*.ts"))
    assert all(p.read_bytes() == expected[p.name] for p in parts)
    envelope = folder / NAME
    raw = envelope.read_bytes()
    envelope.write_bytes(raw[:-1])
    with pytest.raises(ValueError, match="身份"):
        await prepare_native(database, root, sid, phase="input")
    envelope.write_bytes(raw)
    assert await prepare_native(database, root, sid, phase="input") == proof.size
    assert not await advance(database, root, sid)
    envelope.write_bytes(raw[:-1])
    with pytest.raises(ValueError, match="身份"):
        await advance(database, root, sid)
    assert (folder / (".reclaim-" + parts[0].name)).read_bytes() == expected[parts[0].name]
    envelope.write_bytes(raw)
    for _ in range(2 * len(parts) - 1):
        done = await advance(database, root, sid)
    assert done
    assert not any(p.exists() for p in parts)
    assert not list(folder.glob(".reclaim-*"))
    async with database.session() as db:
        finished = await db.get_one(RecordingRun, run.id)
        plan = (
            await db.execute(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
        assert plan["status"] == "DONE"
        assert plan["released_bytes"] == ts_size + proof.size
        video = Video(**json.loads((folder / "manifest.json").read_bytes())["videos"][0])
        blob = (
            await db.execute(select(MediaBlob).where(MediaBlob.sha256 == video.digest))
        ).scalar_one()
    await asyncio.to_thread(check_run, root, finished, [(video, blob)])
    out = root / "after"
    out.mkdir()
    await asyncio.to_thread(envelopes.restore, folder, finished, plan["envelope"], out)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == expected


def test_restart_and_independent_recovery(tmp_path: Path) -> None:
    root = tmp_path.resolve()

    async def execute() -> None:
        database = _database()
        try:
            await _exercise(root, database)
        finally:
            await database.dispose()

    asyncio.run(execute())
