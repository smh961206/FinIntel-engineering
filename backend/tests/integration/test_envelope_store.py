"""仅临时 PG 和合成 FLV。进程崩溃后由另一连接校验持久凭据。"""

import asyncio
import hashlib
import json
import multiprocessing
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from threading import Event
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
    RecordingGap,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording import envelope_store as envelopes
from finintel.recording import reclaim
from finintel.recording.archive_check import check_run
from finintel.recording.cleanup_preview import cleanup_preview
from finintel.recording.independent import NAME
from finintel.recording.input_journal import InputEvidence, InputJournal
from finintel.recording.lease import Ticket, Video
from finintel.recording.reclaim import (
    advance,
    drain_isolated,
    prepare,
    prepare_native,
    step_isolated,
    sweep_isolated,
)
from finintel.recording.reclaim_status import ENVELOPE_PREFIX, PLAN_PREFIX
from finintel.recording.rolling import live_rolling_policy
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream
from test_input_recovery import Store, _sample

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _database() -> Database:
    return Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))


async def _sample_run(
    database: Database,
    root: Path,
    previous: RecordingRun | None = None,
    *,
    source: Path | None = None,
) -> RecordingRun:
    if previous is None:
        creator, content, sid = await create_live(database)
        offset, number = 0, 1
    else:
        sid = previous.session_id
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
            creator, content = live.creator_id, live.content_id
        offset, number = previous.process_info["last_end_ms"], previous.run_no + 1

    async def chunks() -> AsyncIterator[bytes]:
        if source is not None:
            with source.open("rb") as data:
                while block := data.read(128 * 1024):
                    yield block
            return
        sample = _sample(10 + number * 2, "flv", b_frames=True)
        for start in range(0, len(sample), 32768):
            yield sample[start : start + 32768]

    async def ready(ticket: Ticket) -> None:
        return None

    class RunStore(Store):
        async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
            ticket = await super().acquire(creator_id, session_id, info)
            self.ticket = replace(ticket, run_no=number, fence=number)
            return self.ticket

    store = RunStore()
    start = datetime.now(UTC)
    policy = live_rolling_policy(root) if source is not None else None
    result = await RecorderSupervisor(root, store, rolling=policy).capture(
        Session(sid, start, run_no=number - 1, last_end_ms=offset or None),
        creator,
        TrialStream(chunks(), continuous=True),
        start_ms=offset,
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
        run_no=number,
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

    # 模拟短场任务早已启用，本次首次部署长场支持。旧长场不回填，旧短场继续补偿。
    size = run.process_info["input_capture"]["size"]
    with patch.object(envelopes, "LONG_START", "test.new.long.start"):
        assert await envelopes.sweep(database, root) is None
        with (
            patch.object(envelopes, "_LEGACY_BYTES", size - 1),
            patch.object(envelopes, "persist", side_effect=AssertionError("历史长场不能补写")),
        ):
            assert await envelopes.sweep(database, root) is None
            async with database.session() as db:
                closed = await db.get_one(LiveSession, run.session_id)
                historical = await envelopes.retention_review(db, closed, [run], has_gaps=False)
                assert any("不自动回填" in reason for reason in historical["保留原因"])
        with (
            patch.object(envelopes, "_LEGACY_BYTES", size),
            patch.object(envelopes, "persist", return_value="READY") as pending,
        ):
            assert await envelopes.sweep(database, root) == rid
            pending.assert_awaited_once_with(database, root, rid)

    # 另一账号在封装读取期间开播。当前线程必须让行，不能提交临时或正式凭据。
    entered = Event()

    def waiting(folder: Path, _run: RecordingRun, _: dict[str, Any], stop: Event) -> None:
        entered.set()
        assert stop.wait(10)
        raise InterruptedError("测试让行")

    with patch.object(envelopes, "encode", waiting):
        running = asyncio.create_task(envelopes.persist(database, root, rid))
        assert await asyncio.to_thread(entered.wait, 10)
        _, _, other = await create_live(database)
        with pytest.raises(InterruptedError, match="录制优先"):
            await asyncio.wait_for(running, 10)
    async with database.session() as db:
        assert not await db.scalar(
            select(Setting.id).where(Setting.key == ENVELOPE_PREFIX + str(rid))
        )
    assert not (folder / envelopes._PENDING).exists()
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
    async with database.session() as db:
        live = await db.get_one(LiveSession, run.session_id)
        review = await envelopes.retention_review(db, live, [run], has_gaps=False)
        assert review["各轮"] == [{"运行": 1, "封装登记": "READY"}]
        assert review["真实回收"] == "关闭"
        assert review["独立重建"] == "未执行"
        assert "音频尚未按最终清单完整登记" in review["保留原因"]
        assert record["seal"]["digest"] not in str(review)
    assert await sweep_isolated(database, root) == (None, "IDLE")
    with pytest.raises(ValueError, match="合成样本"):
        await step_isolated(database, root, run.session_id)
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


async def _finish_asr(database: Database, run: RecordingRun) -> None:
    # 只在临时库对本测试生成的样本构造任务、转写完成和合成标识。
    sid = run.session_id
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
            idempotency_key=str(run.id),
        )
        audio = MediaBlob(
            sha256=hashlib.sha256(run.id.bytes).hexdigest(),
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
                start_ms=run.process_info["start_ms"],
                end_ms=run.process_info["last_end_ms"],
                precision="PTS",
            )
        )


async def _two_phases(
    database: Database, root: Path, run: RecordingRun, expected: dict[str, bytes]
) -> None:
    sid = run.session_id
    folder = root / run.id.hex
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    parts = list(proof.paths(folder))
    assert len(parts) > 1
    await _finish_asr(database, run)
    with pytest.raises(ValueError, match="先核销 TS"):
        await prepare_native(database, root, sid, phase="input")
    with pytest.raises(ValueError, match="分阶段"):
        await prepare(database, root, sid, include_input=True)
    ts_size = await prepare_native(database, root, sid, phase="ts")
    assert ts_size == sum(len(v) for k, v in expected.items() if k.startswith("spool-"))
    with pytest.raises(ValueError, match="先核销 TS"):
        await prepare_native(database, root, sid, phase="input")
    # 模拟上版未完成的内联计划，按原计划续接，不能另建同阶段凭据。
    async with database.session_factory.begin() as db:
        saved = (
            await db.execute(select(Setting).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
        inline = await reclaim._expanded(db, sid, saved.value)
        assert inline.pop("evidence_sha256")
        saved.value = inline
        frozen = (
            await db.execute(select(Setting).where(Setting.key == reclaim._evidence_key(sid, "ts")))
        ).scalar_one()
        frozen.key = "test.legacy." + frozen.key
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
        plan = await reclaim._expanded(db, sid, plan)
        video = Video(**json.loads((folder / "manifest.json").read_bytes())["videos"][0])
        blob = (
            await db.execute(select(MediaBlob).where(MediaBlob.sha256 == video.digest))
        ).scalar_one()
    await asyncio.to_thread(check_run, root, finished, [(video, blob)])
    out = root / "after"
    out.mkdir()
    await asyncio.to_thread(
        envelopes.restore, folder, finished, plan["envelopes"][str(run.id)], out
    )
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


def test_automatic_closeout_with_two_runs(tmp_path: Path) -> None:
    root = tmp_path.resolve()

    async def execute() -> None:
        database = _database()
        try:
            await _automatic(database, root)
        finally:
            await database.dispose()

    asyncio.run(execute())


async def _automatic(database: Database, root: Path) -> None:
    with patch(
        "finintel.recording.continuous_processor.InputJournal",
        partial(InputJournal, part_bytes=65537),
    ):
        first = await _sample_run(database, root)
        second = await _sample_run(database, root, first)
    sid = first.session_id
    folders = [root / r.id.hex for r in (first, second)]
    original = {
        path: path.read_bytes()
        for folder in folders
        for pattern in ("spool-*.ts", "capture-input.flv", "*.part", "video-*.mkv")
        for path in folder.glob(pattern)
    }
    ts = {p for p in original if p.suffix == ".ts"}
    inputs = {p for p in original if p.suffix in (".flv", ".part")}
    assert len(ts) >= 4
    assert len(inputs) >= 4
    await _finish_asr(database, first)
    assert await sweep_isolated(database, root) == (sid, "BLOCKED")
    assert not any((f / NAME).exists() for f in folders)
    await _finish_asr(database, second)
    _, _, other = await create_live(database)
    assert await sweep_isolated(database, root) == (None, "BUSY")
    async with database.session_factory.begin() as db:
        live = await db.get_one(LiveSession, other)
        live.state, live.ended_at, live.platform_state = "CLOSED", datetime.now(UTC), "OFFLINE"
        r = await db.get_one(RecordingRun, first.id)
        review = {
            "state": "UNVERIFIED",
            "manifest": r.process_info["manifest_sha256"],
            "end_ms": r.process_info["last_end_ms"],
        }
        r.process_info = {**r.process_info, "audio_review_v1": review}
    with pytest.raises(ValueError, match="音频尾段"):
        await step_isolated(database, root, sid)
    async with database.session_factory.begin() as db:
        r = await db.get_one(RecordingRun, first.id)
        r.process_info = {**r.process_info, "audio_review_v1": {**review, "state": "CHECKED"}}
    for _ in folders:
        assert await sweep_isolated(database, root) == (sid, "READY")
    assert await sweep_isolated(database, root) == (sid, "TS_PLANNED")
    async with database.session_factory.begin() as db:
        checkpoint = (
            await db.execute(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
        assert "files" not in checkpoint
        assert "signature" not in checkpoint
        frozen = (
            await db.execute(select(Setting).where(Setting.key == reclaim._evidence_key(sid, "ts")))
        ).scalar_one()
        payload = frozen.value
        assert len(payload["files"]) == len(ts)
        frozen.value = {**payload, "files": payload["files"][:-1]}
    with pytest.raises(ValueError, match="冻结清单"):
        await step_isolated(database, root, sid)
    async with database.session_factory.begin() as db:
        restored = await db.get_one(Setting, frozen.id)
        restored.value = payload
        progress = (
            await db.execute(select(Setting).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
        progress.value = {**checkpoint, "next": 1}
    with pytest.raises(ValueError, match="回收位置"):
        await step_isolated(database, root, sid)
    async with database.session_factory.begin() as db:
        current_progress = await db.get_one(Setting, progress.id)
        current_progress.value = checkpoint
    assert all(p.read_bytes() == data for p, data in original.items())
    async with database.session_factory.begin() as db:
        gap = RecordingGap(
            session_id=sid, reason="DISCONNECT", start_ms=1, end_ms=None, precision="PTS"
        )
        db.add(gap)
    assert await sweep_isolated(database, root) == (sid, "BLOCKED")
    assert all(p.exists() for p in original)
    async with database.session_factory.begin() as db:
        await db.delete(await db.get_one(RecordingGap, gap.id))
    # 第一件隔离后改写另一运行的正式录像，长度和 mtime 不变也必须停止。
    clip = folders[-1] / "video-000000.mkv"
    meta = clip.stat()
    before = original[clip]
    move = reclaim._move

    def change_after_stage(*args: Any, **kwargs: Any) -> None:
        move(*args, **kwargs)
        clip.write_bytes(before[:-1] + bytes([before[-1] ^ 1]))
        os.utime(clip, ns=(meta.st_atime_ns, meta.st_mtime_ns))

    with patch.object(reclaim, "_move", change_after_stage):
        assert await drain_isolated(database, root, steps=10) == {sid: "BLOCKED"}
    assert len(list(folders[0].glob(".reclaim-*.ts"))) == 1
    assert all(p.read_bytes() == original[p] for p in inputs)
    clip.write_bytes(before)
    for i in range(1, len(ts) * 2):
        result = await step_isolated(database, root, sid)
        assert result == ("TS_DONE" if i == len(ts) * 2 - 1 else "ADVANCED")
        assert all(p.read_bytes() == original[p] for p in inputs)
    assert not any(p.exists() for p in ts)
    # 第二运行的凭据损坏，第一运行的原件也须保留。
    last = folders[-1] / NAME
    data = last.read_bytes()
    last.write_bytes(data[:-1])
    assert await sweep_isolated(database, root) == (sid, "BLOCKED")
    assert all(p.exists() for p in inputs)
    last.write_bytes(data)
    await database.engine.dispose()
    assert await step_isolated(database, root, sid) == "INPUT_PLANNED"
    last.write_bytes(data[:-1])
    assert await drain_isolated(database, root, steps=100) == {sid: "BLOCKED"}
    assert all(p.exists() for p in inputs)
    last.write_bytes(data)
    assert await drain_isolated(database, root, steps=100) == {sid: "DONE"}
    assert await step_isolated(database, root, sid) == "DONE"
    assert await sweep_isolated(database, root) == (None, "IDLE")
    async with database.session() as db:
        plan = (
            await db.execute(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        ).scalar_one()
        assert plan["released_by_kind"] == {
            kind: {"files": len(paths), "bytes": sum(len(original[p]) for p in paths)}
            for kind, paths in (("input", inputs), ("ts", ts))
        }
        assert plan["released_bytes"] == sum(len(original[p]) for p in ts | inputs)
        for run, folder in zip((first, second), folders, strict=True):
            current = await db.get_one(RecordingRun, run.id)
            assert current.process_info["reclaimed_input"] is True
            assert not list(folder.glob(".reclaim-*"))
            destination = root / ("restored-" + run.id.hex)
            destination.mkdir()
            await asyncio.to_thread(
                envelopes.restore,
                folder,
                current,
                current.process_info["reclaimed_envelope"],
                destination,
            )
            for path, contents in original.items():
                if path.parent != folder:
                    continue
                if path in ts | inputs:
                    assert not path.exists()
                    assert (destination / path.name).read_bytes() == contents
                else:
                    assert path.read_bytes() == contents
        print("双运行自动核销及重建", plan["released_by_kind"])
