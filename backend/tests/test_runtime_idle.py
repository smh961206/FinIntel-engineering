"""按调用次数、事件和模拟时钟验证空闲开销，避免用宿主机瞬时 CPU 做断言。"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest
import yaml

from finintel import live_maintenance, live_media_cleanup
from finintel.db.notifications import MEDIA_CLEANUP_CHANNEL, notify_media_cleanup
from finintel.heartbeat import measure_activity, read_heartbeat, write_heartbeat
from finintel.live_media_cleanup import CleanupChecks, LiveMediaCleanupPlan
from finintel.recording.retirement import DIRECTORIES, LIVE_DELETE_PREFIX
from finintel.runtime import scheduler
from finintel.runtime.events import EventStreamStore
from finintel.runtime.models import ResetReason


def test_stream_at_high_watermark_skips_payload_query_but_still_validates_epoch() -> None:
    async def exercise() -> None:
        epoch = uuid4()
        session = MagicMock()
        control = Mock()
        control.one_or_none.return_value = (epoch, 80, 21)
        session.execute = AsyncMock(return_value=control)
        store = EventStreamStore(Mock())
        sessions = MagicMock()
        sessions.return_value.__aenter__.return_value = session
        with patch.object(store, "_sessions", sessions):
            current = await store.read_batch(expected_epoch=epoch, after=80)
            assert current.reset_reason is None
            assert not current.state.events
            rotated = await store.read_batch(expected_epoch=uuid4(), after=80)
            assert rotated.reset_reason == ResetReason.EPOCH_CHANGED
            assert session.execute.await_count == 2
            control.scalars.return_value.all.return_value = []
            await store.read_batch(expected_epoch=epoch, after=79)
            assert session.execute.await_count == 4

    asyncio.run(exercise())


def test_batch_cpu_weights_set_on_both_replicas_only() -> None:
    services = yaml.safe_load((Path(__file__).parents[2] / "compose.yaml").read_text())["services"]
    batch = {key for key in services if key.startswith("batch-worker-")}
    assert batch == {"batch-worker-1", "batch-worker-2"}
    for key in batch:
        service = services[key]
        assert service["cpu_shares"] == 256
        assert "cpus" not in service
        assert "cpu_quota" not in service
        assert service["environment"]["FININTEL_WORKER_MAINTENANCE"] == "0"
    for key in ("collector", "worker", "db", "scheduler"):
        assert services[key].get("cpu_shares", 1024) > 256


def test_maintenance_periods_are_explicit_and_preserve_live_work() -> None:
    assert live_maintenance.SCAN_SECONDS == {
        "recording": 1,
        "audio": 1,
        "correction": 1,
        "real-correction": 1,
        "holds": 5,
        "reports": 5,
        "index": 5,
        "timeline": 5,
        "entities": 5,
        "expired-leases": 5,
        "topics": 15,
        "summary": 30,
        "reading-layout": 10,
    }


@pytest.mark.parametrize("stage", ["holds", "index", "reports"])
def test_maintenance_drains_pages_before_going_idle(stage: str) -> None:
    cursor = uuid4()
    progressed = (1, cursor) if stage == "holds" else cursor
    no_progress = (0, uuid4()) if stage == "holds" else None
    scan = AsyncMock(side_effect=[progressed, OSError(), no_progress, asyncio.CancelledError()])
    with patch("finintel.live_maintenance.asyncio.sleep", new_callable=AsyncMock) as sleep:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(live_maintenance._poll(stage, scan, interval=5))
        assert [call.args[0] for call in sleep.await_args_list] == [1, 5, 5]
        assert scan.await_args_list[2].args == (cursor,)


def test_cleanup_channel_is_transactional() -> None:
    session = AsyncMock()
    asyncio.run(notify_media_cleanup(session))
    sql, params = session.execute.await_args.args
    assert str(sql) == "SELECT pg_notify(:channel, '')"
    assert params == {"channel": MEDIA_CLEANUP_CHANNEL}


def test_busy_outbox_does_not_trigger_a_cleanup_per_tick(tmp_path: Path) -> None:
    async def run() -> None:
        stop = asyncio.Event()
        started = asyncio.Event()
        busy = 0

        async def recover(*args: object, **kwargs: object) -> int:
            started.set()
            # 慢清理不阻塞任何一次投递。
            await stop.wait()
            return 0

        async def tick(**kwargs: object) -> tuple[int, int]:
            nonlocal busy
            await started.wait()
            busy += 1
            if busy == 40:
                stop.set()
            return (0, 1)

        async def signal(dsn: str, wake: asyncio.Event, cleanup: asyncio.Event) -> None:
            while not stop.is_set():
                wake.set()
                await asyncio.sleep(0)

        with (
            patch.object(scheduler, "scheduler_tick", tick),
            patch.object(scheduler, "listen_outbox_notifications", signal),
            patch.object(scheduler, "resume_live_media_cleanup", side_effect=recover) as clean,
        ):
            await asyncio.wait_for(
                scheduler.run_scheduler_loop(
                    runtime=Mock(),
                    dispatcher=Mock(),
                    media_root=tmp_path,
                    stop=stop,
                    outbox_dsn="fixture",
                    poll_seconds=1,
                ),
                timeout=2,
            )
            assert busy == 40
            assert clean.await_count == 1

    asyncio.run(run())


def test_cleanup_retry_after_error_and_notification_during_scan(tmp_path: Path) -> None:
    async def run() -> None:
        stop, wake = asyncio.Event(), asyncio.Event()
        attempts = 0

        async def sweep(*args: object, **kwargs: object) -> int:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("fixture")
            if attempts == 2:
                wake.set()
                wake.set()
            else:
                stop.set()
            return 0

        async def wait(*, wake: asyncio.Event, stop: asyncio.Event, delay: float) -> None:
            assert delay == 30
            assert wake.is_set() == (attempts == 2)
            assert attempts <= 3

        with (
            patch.object(scheduler, "resume_live_media_cleanup", sweep),
            patch.object(scheduler, "wait_for_scheduler_wakeup", wait),
        ):
            await scheduler.run_media_cleanup_loop(Mock(), tmp_path, wake, stop)
        assert attempts == 3

    asyncio.run(run())


def test_completed_plans_do_not_rescan_media_tables(tmp_path: Path) -> None:
    async def run() -> None:
        db = AsyncMock()
        database = MagicMock()
        database.session.return_value.__aenter__ = AsyncMock(return_value=db)
        markers = [
            (LIVE_DELETE_PREFIX + str(uuid4()), datetime.now(UTC), {DIRECTORIES: [uuid4().hex]})
            for _ in range(57)
        ]
        result = Mock()
        result.all.return_value = markers
        db.execute.return_value = result
        checked: CleanupChecks = {}
        with (
            patch.object(live_media_cleanup, "_pending_plan") as plan,
            patch.object(live_media_cleanup, "_pending_directories", return_value=set()) as pending,
        ):
            for _ in range(10):
                await live_media_cleanup.resume_live_media_cleanup(
                    database, tmp_path, checked=checked
                )
            assert len(checked) == 57
            pending.assert_awaited_once()
            plan.assert_not_awaited()
            # 即使目录已消失，跨目录分片仍须核对。模拟到期以及待删除文件。
            key = next(iter(checked))
            checked = dict.fromkeys(checked, 0.0)
            pending.return_value = set(key[2])
            plan.return_value = LiveMediaCleanupPlan(key[0], key[2], (), (), ())
            await live_media_cleanup.resume_live_media_cleanup(database, tmp_path, checked=checked)
            plan.assert_awaited_once_with(database, key[0], key[2])
            assert pending.await_count == 2
            # 清单撤销后不保留旧缓存。
            result.all.return_value = []
            await live_media_cleanup.resume_live_media_cleanup(database, tmp_path, checked=checked)
            assert not checked

    asyncio.run(run())


def test_activity_snapshot_only_records_counts_and_timings(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    with pytest.raises(ValueError, match="凭据"), measure_activity("scan.fixture"):
        raise ValueError("凭据及文件名不能进入心跳")
    write_heartbeat(
        path, role="worker", runtime_mode="fake", capture_enabled=False, paid_calls_enabled=False
    )
    activity = read_heartbeat(path)["activity"]
    assert activity["started_ns"] > 0
    assert (
        activity["counts"]["scan.fixture.calls"] == activity["counts"]["scan.fixture.errors"] == 1
    )
    assert activity["counts"]["scan.fixture.us"] >= 0
    assert "凭据" not in path.read_text()
