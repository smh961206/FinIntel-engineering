"""临时 PG17、合成 MKV、真实 FFmpeg 和进程内 HTTP。"""

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from live_fixture import create_live
from sqlalchemy import select
from test_live_pipeline import synthetic

from finintel.db.models import MediaHold, RecordingGap, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.playback import build_playback_router
from finintel.recording.session import Session
from finintel.recording.supervisor import Capture, RecorderSupervisor

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_live_playback(tmp_path: Path) -> None:
    asyncio.run(_play(tmp_path.resolve(), synthetic(66), synthetic(3)))


def test_deferred_archive_commits_old_run_while_next_run_is_recording(tmp_path: Path) -> None:
    from dataclasses import replace

    from finintel.db.models import MediaSegment, RecordingLease
    from finintel.recording.deferred_archive import finalize_deferred
    from finintel.recording.supervisor import TrialStream

    def make_flv(seconds: int, frequency: int) -> bytes:
        return subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "mpegts",
                "-i",
                "pipe:0",
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-f",
                "flv",
                "pipe:1",
            ],
            input=synthetic(seconds, frequency=frequency),
            stdout=subprocess.PIPE,
            check=True,
            timeout=15,
        ).stdout

    first, second = make_flv(38, 567), make_flv(19, 678)
    root = tmp_path.resolve()

    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        active, release = asyncio.Event(), asyncio.Event()
        worker = None
        try:
            creator, _, sid = await create_live(database)
            prior_store = PgLeaseStore(database, auto_identity="a" * 64, defer_archive=True)

            async def first_chunks() -> AsyncIterator[bytes]:
                yield first
                # 等待录制器实际发布首批滚动分片。
                async with asyncio.timeout(8):
                    while True:
                        async with database.session() as db:
                            current = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == sid)
                            )
                            if current and current.process_info.get("manifest"):
                                break
                        await asyncio.sleep(0.05)

            async def prior_prepare(ticket: Ticket) -> None:
                await prior_store.update(
                    ticket, {"stop_reason": "STREAM_ENDED", "media_requested": True}
                )
                return None

            first_result = await RecorderSupervisor(root, prior_store).capture(
                Session(sid, datetime.now(UTC)),
                creator,
                TrialStream(first_chunks(), continuous=True),
                start_ms=0,
                before_start=prior_prepare,
            )
            assert not first_result.videos
            async with database.session() as db:
                prior = await db.get(RecordingRun, first_result.run_id)
                assert prior
                assert prior.state == "STOPPED"
                assert prior.process_info["deferred_archive"]
                assert not await db.scalar(
                    select(MediaSegment.id).where(MediaSegment.run_id == prior.id)
                )
            next_store = PgLeaseStore(
                database, continue_from=first_result.run_id, auto_identity="a" * 64
            )
            previous, start = await next_store.continuation(sid)

            async def next_chunks() -> AsyncIterator[bytes]:
                yield second
                active.set()
                await release.wait()

            async def next_prepare(ticket: Ticket) -> None:
                return None

            worker = asyncio.create_task(
                RecorderSupervisor(root, next_store).capture(
                    replace(
                        Session(sid, datetime.now(UTC)),
                        last_end_ms=previous,
                        gap_reason="DISCONNECT",
                        gap_precision="WALL_CLOCK_ESTIMATE",
                    ),
                    creator,
                    TrialStream(next_chunks(), continuous=True),
                    start_ms=start,
                    before_start=next_prepare,
                )
            )
            await asyncio.wait_for(active.wait(), timeout=10)
            app = FastAPI()

            async def guard() -> None:
                return None

            app.include_router(build_playback_router(database, guard, root))
            url = f"/live-sessions/{sid}/hls/{first_result.run_id}"
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                view = (await client.get(f"/live-sessions/{sid}/playback")).json()
                assert not view["items"]
                assert view["history"][0]["start_ms"] == 0
                assert (await client.get(url + "/index.m3u8")).status_code == 404
                listing = await client.get(url + "/index.m3u8?history_start_ms=0")
                assert "#EXT-X-ENDLIST" in listing.text
                assert (await client.get(url + "/0.ts?history_start_ms=0")).content == (
                    root / first_result.run_id.hex / "spool-000000.ts"
                ).read_bytes()
                assert (await client.get(url + "/0.ts?history_start_ms=1")).status_code == 404
                await finalize_deferred(database, root, first_result.run_id)
                assert (await client.get(url + "/0.ts?history_start_ms=0")).status_code == 404
                view = (await client.get(f"/live-sessions/{sid}/playback")).json()
                assert not view["history"]
                assert view["items"][0]["kind"] == "VIDEO"

            async with database.session() as db:
                prior = await db.get(RecordingRun, first_result.run_id)
                assert prior
                assert prior.process_info["manifest"] == "manifest.json"
                assert "deferred_archive" not in prior.process_info
                assert prior.process_info["last_end_ms"] == previous
                assert await db.scalar(
                    select(MediaSegment.id).where(MediaSegment.run_id == prior.id)
                )
                lease = await db.scalar(
                    select(RecordingLease).where(RecordingLease.creator_id == creator)
                )
                assert lease
                assert lease.owner_id != str(first_result.run_id)
                assert prior.process_info["media_gap_validation"] == "VERIFIED"
                assert prior.process_info["audio_joins"] == []
                from unittest.mock import AsyncMock, patch
                from uuid import UUID

                from finintel.recording.live_hls import LiveWindow, Snapshot
                from finintel.recording.playback import playback_index

                # 只替代滚动尾片的发布时间，其余运行、续接位置和租约来自真实 PG。
                window = LiveWindow(
                    run_id=UUID(lease.owner_id), start_ms=start, end_ms=start + 6000
                )
                published = Snapshot(window, sid, lease.fence, "", "")
                with patch(
                    "finintel.recording.playback.snapshot", AsyncMock(return_value=published)
                ):
                    index = await playback_index(database, sid)
                assert index.live == window
                assert start > previous
                assert index.items[-1].gap_cause == "DISCONNECT"
                assert index.items[-1].gap_precision == "WALL_CLOCK_ESTIMATE"
            assert not worker.done()
            release.set()
            result = await worker
            assert result.videos[0].start_ms == start
            # 重复对账不产生新媒体或覆盖原件。
            await finalize_deferred(database, root, first_result.run_id)
            assert (root / first_result.run_id.hex / "capture-input.flv").read_bytes() == first
        finally:
            release.set()
            if worker is not None:
                await asyncio.gather(worker, return_exceptions=True)
            await database.dispose()

    asyncio.run(exercise())


def test_unclosed_input_checkpoint_recovers_without_overwriting_raw_media(tmp_path: Path) -> None:
    from finintel.recording.playback import playback_index
    from finintel.recording.reconcile import recover_real_prefix
    from finintel.recording.supervisor import TrialStream
    from finintel.recording.tail import verify_tail

    root = tmp_path.resolve()
    flv = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=synthetic(17),
        stdout=subprocess.PIPE,
        check=True,
        timeout=15,
    ).stdout

    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, _, sid = await create_live(database)

            async def chunks() -> AsyncIterator[bytes]:
                yield flv
                # 模拟在数据库已经确认检查点但尚未正常关闭原始输入时发生故障。
                async with asyncio.timeout(10):
                    while True:
                        async with database.session() as db:
                            run = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == sid)
                            )
                            if run and run.process_info.get("input_checkpoint"):
                                break
                        await asyncio.sleep(0.05)
                raise OSError("fixture collector interruption")

            async def prepare(ticket: Ticket) -> None:
                return None

            with pytest.raises(OSError, match="fixture collector interruption"):
                await RecorderSupervisor(root, PgLeaseStore(database)).capture(
                    Session(sid, datetime.now(UTC)),
                    creator,
                    TrialStream(chunks(), continuous=True),
                    start_ms=0,
                    before_start=prepare,
                )
            async with database.session() as db:
                run = await db.scalar(select(RecordingRun).where(RecordingRun.session_id == sid))
                assert run
                assert run.state == "INTERRUPTED"
                assert "input_capture" not in run.process_info
                assert run.process_info["input_checkpoint"]["size"] == len(flv)
                run_id = run.id
            folder = root / run_id.hex
            # 真正的强制退出可能发生在磁盘写入后、检查点事务提交前。模拟在
            # 最后已提交前缀之后仍有未登记字节，恢复不得改写原件或消费该后缀。
            assert (folder / "capture-input.flv").read_bytes() == flv
            with (folder / "capture-input.flv").open("ab") as raw:
                raw.write(b"uncommitted suffix")
            assert (folder / "capture-input.flv").read_bytes() == flv + b"uncommitted suffix"
            await recover_real_prefix(database, root, sid, run_id)
            async with database.session() as db:
                run = await db.get(RecordingRun, run_id)
                assert run
                assert run.process_info["raw_recovery"]
                assert verify_tail(root, run).videos[-1].end_ms >= 16900
            index = await playback_index(database, sid)
            assert index.items[0].kind == "VIDEO"
            assert (folder / "capture-input.flv").read_bytes() == flv + b"uncommitted suffix"
        finally:
            await database.dispose()

    asyncio.run(exercise())


async def _play(root: Path, source: bytes, tail: bytes) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        recorder = RecorderSupervisor(root, PgLeaseStore(database))
        capture = await recorder.capture(
            Session(session, datetime.now(UTC)), creator, source, start_ms=0
        )
        end = capture.videos[-1].end_ms
        await recorder.capture(
            capture.session.observe("LIVE", datetime.now(UTC), matched_session=session),
            creator,
            tail,
            start_ms=end + 5000,
        )
        allowed = False

        async def guard() -> None:
            if not allowed:
                raise HTTPException(401)

        app = FastAPI()
        app.include_router(build_playback_router(database, guard, root))
        url = f"/live-sessions/{session}/playback"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(url)).status_code == 401
            allowed = True
            response = await client.get(url)
            assert response.status_code == 200, response.text
            a, b, gap, c = response.json()["items"]
            assert a["end_ms"] == b["start_ms"] == capture.videos[1].start_ms
            assert gap == dict(
                kind="GAP",
                segment_id=None,
                start_ms=end,
                end_ms=end + 5000,
                gap_cause="DISCONNECT",
                gap_precision="PTS",
                audio_continuous=False,
            )
            async with database.session_factory.begin() as db:
                saved = (
                    await db.scalars(select(RecordingGap).where(RecordingGap.session_id == session))
                ).one()
                saved.reason = "CAPTURE_PAUSE"
                saved.precision = "WALL_CLOCK_ESTIMATE"
            pause = (await client.get(url)).json()["items"][2]
            assert pause["gap_cause"] == "CAPTURE_PAUSE"
            assert pause["gap_precision"] == "WALL_CLOCK_ESTIMATE"
            assert c["start_ms"] == gap["end_ms"]
            clip = url + "/" + b["segment_id"]
            allowed = False
            assert (await client.get(clip)).status_code == 401
            allowed = True
            assert (await client.get(clip.replace(str(session), str(uuid4())))).status_code == 404
            data = await client.get(clip)
            assert data.status_code == 200
            assert data.content[4:8] == b"ftyp"
            archive = f"/live-sessions/{session}/archive-hls/{a['segment_id']}"
            allowed = False
            assert (await client.get(archive + "/index.m3u8")).status_code == 401
            allowed = True
            playlist = await client.get(archive + "/index.m3u8")
            assert playlist.status_code == 200, playlist.text
            assert "#EXT-X-PLAYLIST-TYPE:VOD\n" in playlist.text
            assert playlist.text.count("#EXTINF:") == 2
            assert "#EXT-X-DISCONTINUITY\n" in playlist.text
            assert "#EXT-X-ENDLIST\n" in playlist.text
            assert (
                await client.get(url + "/archive-hls/" + b["segment_id"] + "/index.m3u8")
            ).status_code == 404
            assert (await client.get(archive + "/2.ts")).status_code == 404
            for sequence in range(2):
                part = await client.get(archive + f"/{sequence}.ts")
                assert part.status_code == 200, part.text
                assert part.content.startswith(b"\x47")
                assert part.headers["content-type"].startswith("video/mp2t")
                decoded = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-protocol_whitelist",
                        "pipe",
                        "-f",
                        "mpegts",
                        "-i",
                        "pipe:0",
                        "-show_entries",
                        "stream=codec_type",
                        "-of",
                        "csv=p=0",
                    ],
                    input=part.content,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=True,
                )
                assert decoded.stdout.decode().split() == ["video", "audio"]
            partial = await client.get(clip, headers={"Range": "bytes=5-16"})
            assert partial.status_code == 206
            assert partial.content == data.content[5:17]
            # 模拟旧 Range、预载和新定位同时占用回放槽位。
            overlaps = await asyncio.gather(
                *(client.get(clip, headers={"Range": "bytes=5-16"}) for _ in range(3))
            )
            assert all(item.status_code == 206 for item in overlaps)
            assert all(item.content == data.content[5:17] for item in overlaps)
            assert (
                await client.get(clip, headers={"Range": "bytes=999999999-"})
            ).status_code == 416
            # 仅在临时库模拟已封存试录的状态，不访问平台。
            async with database.session_factory.begin() as db:
                run = await db.get(RecordingRun, capture.run_id)
                assert run
                run.state = "STOPPED"
                run.process_info = {**run.process_info, "synthetic": False}
            assert (await client.get(clip)).status_code == 200
            video = capture.videos[1].path
            original = video.read_bytes()
            video.write_bytes(b"x" + original[1:])
            assert (await client.get(clip)).status_code == 409
            video.unlink()
            video.symlink_to(capture.videos[0].path)
            assert (await client.get(clip)).status_code == 503
            async with database.session() as db:
                assert not await db.scalar(
                    select(MediaHold.id).where(
                        MediaHold.reason == "playback", MediaHold.released_at.is_(None)
                    )
                )
    finally:
        await database.dispose()


def test_live_window(tmp_path: Path) -> None:
    asyncio.run(_window(tmp_path.resolve()))


async def _window(root: Path) -> None:
    import json
    from datetime import timedelta

    from finintel.db.models import RecordingLease
    from finintel.recording.rolling import publish_manifest

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        recorder = RecorderSupervisor(root, PgLeaseStore(database))
        capture = await recorder.capture(
            Session(sid, datetime.now(UTC)), creator, synthetic(36), start_ms=0
        )
        rid = capture.run_id
        folder = root / rid.hex
        final = json.loads((folder / "manifest.json").read_bytes())
        pieces = final["segments"][len(final["videos"]) :][:5]
        filename = "rolling-000001.json"
        data = {key: final[key] for key in ("run", "session", "fence")}
        data.update(segments=pieces, spool_sha256=final["spool_sha256"][:5])
        other, _, target = await create_live(database)
        ticket = await PgLeaseStore(database).acquire(
            other, target, {"synthetic": True, "start_ms": 0}
        )
        active = root / ticket.run_id.hex
        active.mkdir()
        for piece in pieces:
            (active / piece[0]).write_bytes((folder / piece[0]).read_bytes())
        data.update(run=str(ticket.run_id), session=str(target), fence=ticket.fence)
        digest = publish_manifest(active / filename, data)
        async with database.session_factory.begin() as db:
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            run.state = "RECORDING"
            run.process_info = {
                **run.process_info,
                "manifest": filename,
                "manifest_sha256": digest,
                "last_end_ms": pieces[-1][2],
            }
        allowed = False

        async def guard() -> None:
            if not allowed:
                raise HTTPException(401)

        app = FastAPI()
        app.include_router(build_playback_router(database, guard, root))
        url = f"/live-sessions/{target}/hls/{ticket.run_id}"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(url + "/index.m3u8")).status_code == 401
            assert (await client.get(url + "/1.ts")).status_code == 401
            allowed = True
            response = await client.get(f"/live-sessions/{target}/playback")
            assert response.json()["live"]["end_ms"] == pieces[-1][2]
            playlist = await client.get(url + "/index.m3u8")
            assert playlist.text.count("#EXTINF:") == 5
            assert "spool" not in playlist.text
            assert (await client.get(url + "/0.ts")).content == (active / pieces[0][0]).read_bytes()
            assert (await client.get(url + "/5.ts")).status_code == 404
            assert (
                await client.get(url.replace(str(target), str(sid)) + "/0.ts")
            ).status_code == 404
            # 前五片之外的最新已关闭分片同样绑定会话、运行、租约与摘要。
            async with database.session_factory.begin() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                first = pieces[0]
                saved = dict(run.process_info)
                tail = [[*first[1:], data["spool_sha256"][0]]]
                run.process_info = {"start_ms": 0, "hls_tail": tail}
            window = (await client.get(f"/live-sessions/{target}/playback")).json()["live"]
            assert window["start_ms"] == 0
            assert window["end_ms"] == pieces[0][2]
            assert (await client.get(url + "/index.m3u8")).text.count("#EXTINF:") == 1
            assert (await client.get(url + "/0.ts")).status_code == 200
            assert (await client.get(url + "/1.ts")).status_code == 404
            # 同一运行出现片内时钟跳变，仅跳过超长片，恢复时沿用原始序号。
            end = pieces[-1][2]
            (active / "spool-000006.ts").write_bytes((active / first[0]).read_bytes())
            async with database.session_factory.begin() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                run.process_info = {
                    **saved,
                    "hls_tail": [
                        [end, end + 33000, first[3], data["spool_sha256"][0]],
                        [end + 33000, end + 39000, first[3], data["spool_sha256"][0]],
                    ],
                }
            window = (await client.get(f"/live-sessions/{target}/playback")).json()["live"]
            assert (window["start_ms"], window["end_ms"]) == (end + 33000, end + 39000)
            playlist = await client.get(url + "/index.m3u8")
            assert "#EXT-X-MEDIA-SEQUENCE:6\n" in playlist.text
            assert (await client.get(url + "/5.ts")).status_code == 404
            assert (await client.get(url + "/6.ts")).status_code == 200
            async with database.session_factory.begin() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                run.process_info = {**saved, "hls_tail": tail}
            assert (await client.get(url + "/index.m3u8")).status_code == 404
            async with database.session_factory.begin() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                run.process_info = saved
            (active / pieces[0][0]).write_bytes(b"bad")
            assert (await client.get(url + "/0.ts")).status_code == 503
            async with database.session_factory.begin() as db:
                lease = await db.scalar(
                    select(RecordingLease).where(RecordingLease.session_id == target)
                )
                assert lease
                lease.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            assert (await client.get(url + "/index.m3u8")).status_code == 404
            # 临时库由多个用例共用。结束本用例的人造过期运行，防止其他测试
            # 在不同的临时媒体目录对账时读到它。
            async with database.session_factory.begin() as db:
                expired = await db.get(RecordingRun, ticket.run_id)
                assert expired is not None
                expired.ended_at = datetime.now(UTC)
                expired.state = "INTERRUPTED"
    finally:
        await database.dispose()


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("reconcile", [False, True])
def test_raw_input_recovery_is_registered_and_playable(
    tmp_path: Path, platform: str, reconcile: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finintel.db.models import LiveSession, PlatformAccount
    from finintel.recording.archive_check import check_run
    from finintel.recording.playback import _videos, playback_index
    from finintel.recording.supervisor import TrialStream
    from finintel.recording.tail import _final, verify_tail

    root = tmp_path.resolve()
    # 临时数据库在参数化用例间共享，媒体目录分别隔离；使用不同内容，避免
    # 确定性重封装命中另一个测试目录的合法内容去重记录。
    duration = 8 + (platform == "douyin") + 2 * reconcile

    flv = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=synthetic(duration),
        stdout=subprocess.PIPE,
        check=True,
        timeout=15,
    ).stdout

    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, _, sid = await create_live(database)
            if platform == "douyin":
                async with database.session_factory.begin() as db:
                    live = await db.get(LiveSession, sid)
                    assert live
                    account = await db.get(PlatformAccount, live.account_id)
                    assert account
                    account.platform, account.room_id, account.web_rid = "douyin", None, "123"
                    account.platform_user_id = str(creator.int)
                    account.external_uid = "sec" + creator.hex
            child = None
            spawn = asyncio.create_subprocess_exec

            async def tracked(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
                nonlocal child
                child = await spawn(*args, **kwargs)
                return child

            monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)

            async def chunks() -> AsyncIterator[bytes]:
                for offset in range(0, len(flv), 1024):
                    yield flv[offset : offset + 1024]
                    if offset == 2048:
                        assert child is not None
                        child.kill()
                        await child.wait()
                    await asyncio.sleep(0)

            async def prepare(ticket: Ticket) -> None:
                return None

            async def capture() -> Capture:
                return await RecorderSupervisor(root, PgLeaseStore(database)).capture(
                    Session(sid, datetime.now(UTC)),
                    creator,
                    TrialStream(chunks(), continuous=True),
                    start_ms=0,
                    before_start=prepare,
                )

            if reconcile:
                from finintel.recording import supervisor
                from finintel.recording.reconcile import recover_real_prefix

                def interrupt(*args: object, **kwargs: object) -> None:
                    raise OSError("恢复前进程中断样本")

                with monkeypatch.context() as patch:
                    patch.setattr(supervisor, "recover_input", interrupt)
                    with pytest.raises(OSError, match="恢复前进程中断"):
                        await capture()
                async with database.session() as db:
                    run = await db.scalar(
                        select(RecordingRun).where(RecordingRun.session_id == sid)
                    )
                    assert run
                    assert run.state == "INTERRUPTED"
                    run_id = run.id
                await recover_real_prefix(database, root, sid, run_id)
            else:
                run_id = (await capture()).run_id
            index = await playback_index(database, sid)
            assert len(index.items) == 1
            assert index.items[0].kind == "VIDEO"
            assert index.items[0].start_ms == 0
            assert index.items[0].end_ms is not None
            assert index.items[0].end_ms >= duration * 1000 - 100
            async with database.session() as db:
                run = await db.get(RecordingRun, run_id)
                assert run
                assert run.state == ("INTERRUPTED" if reconcile else "STOPPED")
                assert run.process_info["media_validation_state"] == "PARTIAL"
                assert run.process_info["ffmpeg_error_code"] in ("SIGNAL", "EARLY_EXIT")
                assert run.process_info["raw_recovery"]["videos"]
                registered = (await db.execute(_videos(sid))).one()
            folder = root / run_id.hex
            assert (folder / "capture-input.flv").read_bytes() == flv
            if reconcile:
                videos = verify_tail(root, run).videos
            else:
                videos, _, _ = _final(folder, run, run.process_info["manifest_sha256"])
            await asyncio.to_thread(check_run, tmp_path, run, [(videos[0], registered[2])])
        finally:
            await database.dispose()

    asyncio.run(exercise())
