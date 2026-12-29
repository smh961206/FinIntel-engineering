"""独立 PG17，合成双轨登记与音频封存，无供应商网络。"""

import asyncio
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from live_fixture import create_live
from pydantic import SecretStr
from sqlalchemy import func, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import Document, LiveSession, MediaSegment, RecordingRun, Report, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_policy import enable_standard_processing
from finintel.recording.audio_status import audio_dispatch_confirmed
from finintel.recording.closeout_patrol import check_once
from finintel.recording.dispatch import dispatch_audio
from finintel.recording.lease import Ticket, Video, register_capture
from finintel.recording.recovery import recover_page
from finintel.runtime.config import load_runtime_config
from finintel.timeline.closeout import pending_audio
from finintel.timeline.transcript_final import ready_coverage

REPO = Path(__file__).resolve().parents[3]

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("probe_fails", [False, True])
def test_archive_resume(tmp_path: Path, probe_fails: bool) -> None:
    asyncio.run(_resume(tmp_path, probe_fails=probe_fails))


def test_late_after_report(tmp_path: Path) -> None:
    asyncio.run(_resume(tmp_path, probe_fails=False, late=True))


async def _resume(root: Path, *, probe_fails: bool, late: bool = False) -> None:
    from test_archive_audio import media

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, cid, sid = await create_live(database)
        _, _, other = await create_live(database)
        prefix, video = media()
        rid = uuid4()
        folder = root / rid.hex
        folder.mkdir()
        (folder / "spool-000000.ts").write_bytes(prefix)
        (folder / "video-000000.mkv").write_bytes(video)
        manifest = json.dumps(
            {
                "session": str(sid),
                "run": str(rid),
                "fence": 1,
                "segments": [["spool-000000.ts", 0, 1420, len(prefix)]],
                "spool_sha256": [hashlib.sha256(prefix).hexdigest()],
            }
        ).encode()
        (folder / "manifest.json").write_bytes(manifest)
        digest = hashlib.sha256(manifest).hexdigest()
        async with database.session_factory.begin() as db:
            await enable_standard_processing(db)
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = datetime.now(UTC)
            run = RecordingRun(
                id=rid,
                session_id=sid,
                run_no=1,
                fence=1,
                started_at=live.detected_at,
                state="INTERRUPTED",
                ended_at=live.ended_at,
                process_info={
                    "auto_identity": "fixture",
                    "continuous": True,
                    "synthetic": False,
                    "manifest": "manifest.json",
                    "manifest_sha256": digest,
                    "audio_batches": 1,
                    "last_end_ms": 1420,
                    "start_ms": 0,
                },
            )
            db.add(run)

        def reject(request: httpx.Request) -> httpx.Response:
            raise AssertionError("本测试不执行外呼")

        provider = DeepSeekASRProvider(
            root,
            SecretStr("fixture"),
            rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
            price_version="fixture",
            transport=httpx.MockTransport(reject),
        )
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(REPO),
            config_dir=REPO / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=provider,
            real_sessions=(sid,),
        )

        async def scan() -> None:
            await dispatch_audio(
                app.runtime, stack.providers, root, rid, missing_only=True, real_sessions=(sid,)
            )

        await scan()
        async with database.session_factory.begin() as db:
            assert await db.scalar(pending_audio(sid)) == rid
            with pytest.raises(ValueError, match="尾片仍在登记"):
                await ready_coverage(db, sid)
            recovered = await db.get(RecordingRun, rid)
            assert recovered
            if late:
                recovered.process_info = {
                    **recovered.process_info,
                    "input_protocol": "FLV",
                    "stop_error_stage": "FINALIZE",
                    "stop_error_type": "FlvContinuityError",
                    "input_capture": {"fixture": True},
                }
        if late:
            from finintel.recording.audio_review import _blocked

            class Clock:
                minutes = 10

                @classmethod
                def now(cls, tz: object = None) -> datetime:
                    return datetime.now(UTC) + timedelta(minutes=cls.minutes)

            with patch("finintel.recording.audio_review.datetime", Clock):
                await scan()
                async with database.session() as db:
                    assert await db.scalar(pending_audio(sid)) == rid
                Clock.minutes = 31
                await scan()
            async with database.session_factory.begin() as db:
                assert not await db.scalar(pending_audio(sid))
                doc = Document(kind="report", content_id=cid)
                db.add(doc)
                await db.flush()
                db.add(
                    Report(
                        document_id=doc.id,
                        kind="live_transcript",
                        content_id=cid,
                        report_key=f"transcript_final_v1:{sid}",
                    )
                )
        async with database.session_factory.begin() as db:
            recovered = await db.get(RecordingRun, rid)
            assert recovered
            recovered.process_info = {**recovered.process_info, "recovered_video_end_ms": 3200}
            if late:
                assert await _blocked(db, live, recovered) == "FROZEN"
                recovered.process_info = {
                    **recovered.process_info,
                    "independent_video_recovery": {"after_end": {"event_id": 1}},
                }
                await db.flush()
                assert await _blocked(db, live, recovered) is None
                baseline = recovered.process_info
                for invalid in ({"late_tail_v1": False}, {"skipped": [0]}, {"state": "FROZEN"}):
                    recovered.process_info = {
                        **baseline,
                        "audio_review_v1": {**baseline["audio_review_v1"], **invalid},
                    }
                    assert await _blocked(db, live, recovered) == "FROZEN"
                recovered.process_info = baseline
                unknown = Task(
                    id=uuid4(),
                    kind="live.summary",
                    content_id=cid,
                    state="RETRY_WAITING",
                    control_reason="unknown_external_side_effect",
                    idempotency_key=str(uuid4()),
                )
                db.add(unknown)
                await db.flush()
                assert await _blocked(db, live, recovered) == "WAIT_RECONCILIATION"
                unknown.state = "SUCCESS"
                unknown.control_reason = None
            await register_capture(
                db,
                Ticket(creator, sid, rid, 1, 1, True),
                (
                    Video(
                        "video-000000.mkv", hashlib.sha256(video).hexdigest(), len(video), 0, 3200
                    ),
                ),
                [],
                datetime.now(UTC),
            )
        assert await check_once(database, {}, session_id=sid) == {"暂缓": "有受保护直播或录制"}
        with patch(
            "finintel.recording.audio_review.preview", side_effect=AssertionError
        ) as preview:
            await scan()
            preview.assert_not_called()
        async with database.session_factory.begin() as db:
            peer = await db.get(LiveSession, other)
            assert peer
            peer.ended_at = datetime.now(UTC)
            peer.state = "CLOSED"
            peer.platform_state = "OFFLINE"
        # 第一次超时后另一账号开播，本轮不允许再次读文件或确认完成。
        from finintel.recording.flv_retry import RecordingBusy

        with (
            patch(
                "finintel.recording.audio_review.preview",
                side_effect=subprocess.TimeoutExpired("ffprobe", 12),
            ) as interrupted,
            patch("finintel.recording.audio_review.require_idle", side_effect=RecordingBusy),
            pytest.raises(RecordingBusy),
        ):
            await scan()
        assert interrupted.await_count == 1
        async with database.session() as db:
            assert await db.scalar(pending_audio(sid)) == rid
        if probe_fails:
            with patch(
                "finintel.recording.audio_review.preview",
                side_effect=subprocess.TimeoutExpired("ffprobe", 12),
            ) as failed:
                await scan()
                assert failed.await_count == 2
                await scan()
                assert failed.await_count == 2
            report = await check_once(database, {}, session_id=sid)
            assert report
            assert not report["待处理"]["音频"]
            review = report["登记毫秒"]["各轮核验"][0]
            assert review["状态"] == "UNVERIFIED"
            assert review["未核原因"] == "PROBE_TIMEOUT"
            assert review["补片数"] == 0
            assert report["当前材料"]["音频缺口"]["毫秒"] > 0
            return
        with (
            patch(
                "finintel.recording.audio_review.enqueue_asr",
                side_effect=RuntimeError("补片已封存"),
            ),
            pytest.raises(RuntimeError, match="补片已封存"),
        ):
            await scan()
        async with database.session() as db:
            assert await db.scalar(pending_audio(sid)) == rid
        waiting = await check_once(database, {}, session_id=sid)
        assert waiting
        assert waiting["待处理"]["音频"]
        assert waiting["登记毫秒"]["未建转写任务"]["区间数"] == 1
        with patch("finintel.recording.audio_review.preview", side_effect=AssertionError):
            with (
                patch(
                    "finintel.recording.audio_review._finish", side_effect=RuntimeError("建单后")
                ),
                pytest.raises(RuntimeError, match="建单后"),
            ):
                await scan()
            completed = {rid: digest} if late else {}
            for _ in range(2):
                await recover_page(
                    app.runtime,
                    stack.providers,
                    root,
                    real_sessions=(sid,),
                    completed_manifests=completed,
                )
        checked = await check_once(database, {}, session_id=sid)
        assert checked
        assert not checked["待处理"]["音频"]
        assert checked["转写"] == "处理中"
        assert checked["副本保护"]["真实回收"] == "关闭"
        assert checked["副本保护"]["保留原因"]
        assert checked["副本保护"]["各轮"][0]["封装登记"] == "未登记"
        assert checked["登记毫秒"]["多任务音频片数"] == 0
        assert checked["登记毫秒"]["开播到发现"] is None
        assert checked["登记毫秒"]["发现到首份媒体"] is None
        assert checked["登记毫秒"]["双轨已证实缺口"] is None
        assert not checked["登记毫秒"]["双轨核验完整"]
        assert checked["登记毫秒"]["音频受影响的录制缺口数"] == 0
        assert checked["登记毫秒"]["各轮核验"][0]["状态"] == "APPENDED"
        assert not checked["整场总结"]["本轮可读"]
        async with database.session() as db:
            assert not await db.scalar(pending_audio(sid))
            done = await db.get(RecordingRun, rid)
            assert done
            assert audio_dispatch_confirmed(done.process_info)
            assert done.process_info["audio_review_v1"]["state"] == "APPENDED"
            assert "reason" not in done.process_info["audio_review_v1"]
            if late:
                assert done.process_info["audio_review_v1"]["late_tail_v1"] is True
            first, second = (
                await db.scalars(
                    select(MediaSegment)
                    .where(MediaSegment.run_id == rid, MediaSegment.track == "audio")
                    .order_by(MediaSegment.sequence_no)
                )
            ).all()
            assert (
                checked["登记毫秒"]["各轮核验"][0]["核实补片毫秒"]
                == second.end_ms - second.start_ms
            )
            assert first.end_ms == second.start_ms
            assert second.end_ms <= 3200
            assert (
                await db.scalar(
                    select(func.count(Task.id)).where(
                        Task.content_id == cid, Task.kind == "live_segment.asr"
                    )
                )
                == 2
            )
            with pytest.raises(ValueError, match="在途文字"):
                await ready_coverage(db, sid)
            snapshot = done.process_info
            for extent in (3300, "3200", 3200.0):
                done.process_info = {**snapshot, "recovered_video_end_ms": extent}
                await db.flush()
                assert not audio_dispatch_confirmed(done.process_info)
                assert await db.scalar(pending_audio(sid)) == rid
            # 升级前已确认的清单不被重新排队。
            done.process_info = {k: v for k, v in snapshot.items() if k != "audio_review_v1"}
            await db.flush()
            assert audio_dispatch_confirmed(done.process_info)
            assert not await db.scalar(pending_audio(sid))
    finally:
        await database.dispose()
