"""本机 FFmpeg 管道与进程身份验证。"""

import asyncio
import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import OperationalError

from finintel.recording.audio import decode_spools
from finintel.recording.lease import LeaseConflict, PgLeaseStore, RecordingDatabaseBusy, Ticket
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, ffmpeg_failure_code


class Store:
    def __init__(self) -> None:
        self.count = 0
        self.events: list[str | None] = []
        self.block = False
        self.started = asyncio.Event()

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        self.count += 1
        return Ticket(creator_id, session_id, uuid4(), self.count, self.count)

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        self.events.append(terminal)
        if "pid" in info:
            self.started.set()
            if self.block:
                await asyncio.Event().wait()


def _database_error(code: str, message: str = "") -> OperationalError:
    cause = Mock(spec=Exception)
    cause.sqlstate = code
    cause.diag = Mock(message_primary=message)
    return OperationalError("fixture", {}, cause)


@pytest.mark.parametrize("code", ["55P03", "40P01", "40001", "57014"])
def test_lease_update_rechecks_fence_once_after_transaction_abort(code: str) -> None:
    store = PgLeaseStore(Mock())
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, True)
    error = _database_error(code, "canceling statement due to statement timeout")
    update = AsyncMock(side_effect=[error, None, error, LeaseConflict(), error, error])
    with patch.object(store, "_update_once", update):
        asyncio.run(store.update(ticket, {"audio_batches": 1}))
        assert update.await_count == 2
        with pytest.raises(LeaseConflict):
            asyncio.run(store.update(ticket, {}))
        with pytest.raises(RecordingDatabaseBusy):
            asyncio.run(store.update(ticket, {}))
        assert update.await_count == 6


@pytest.mark.parametrize("code", ["08006", "57014", "42501"])
def test_lease_does_not_replay_uncertain_cancelled_or_forbidden_write(code: str) -> None:
    store = PgLeaseStore(Mock())
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, True)
    error = _database_error(code, "canceling statement due to user request")
    update = AsyncMock(side_effect=error)
    with patch.object(store, "_update_once", update), pytest.raises(OperationalError):
        asyncio.run(store.update(ticket, {}))
    update.assert_awaited_once()


@pytest.fixture(scope="module")
def source() -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=5:duration=8",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=8",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            "10",
            "-bf",
            "0",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            "pipe:1",
        ],
        timeout=15,
        check=True,
        stdout=subprocess.PIPE,
    ).stdout


def test_single_upstream_and_recovery(tmp_path: Path, source: bytes) -> None:
    store = Store()
    supervisor = RecorderSupervisor(tmp_path, store)
    session = Session(uuid4(), datetime.now(UTC))
    creator = uuid4()
    first = asyncio.run(supervisor.capture(session, creator, source, start_ms=0))
    assert len(first.spools) == 2
    assert len(first.videos) == 1
    manifest = tmp_path / first.run_id.hex / "manifest.json"
    before = manifest.read_bytes()
    assert json.loads(before)["run"] == str(first.run_id)
    assert (
        json.loads(before)["videos"][0]["digest"]
        == hashlib.sha256(first.videos[0].path.read_bytes()).hexdigest()
    )
    audio = asyncio.run(
        decode_spools(
            first.run_id, 0, 0, tuple(p.path.read_bytes() for p in first.spools), tail=True
        )
    )
    assert 7 * 16000 < audio.sample_count < 9 * 16000
    assert first.session.recorder == "RECONNECT_WAIT"
    with pytest.raises(ValueError, match="不允许开录"):
        asyncio.run(supervisor.capture(first.session, creator, source, start_ms=11000))
    confirmed = first.session.observe(
        "LIVE", session.observed_at + timedelta(seconds=12), matched_session=session.session_id
    )
    second = asyncio.run(supervisor.capture(confirmed, creator, source, start_ms=11000))
    assert second.session.run_no == 2
    assert second.gaps[0].start_ms == first.session.last_end_ms
    assert second.gaps[0].end_ms == 11000
    assert second.run_id != first.run_id
    assert manifest.read_bytes() == before


def test_cancel_reaps_child_and_unlocks(tmp_path: Path, source: bytes) -> None:
    async def run() -> None:
        store = Store()
        supervisor = RecorderSupervisor(tmp_path, store)
        session = Session(uuid4(), datetime.now(UTC))
        creator = uuid4()
        store.block = True
        task = asyncio.create_task(supervisor.capture(session, creator, source, start_ms=0))
        await asyncio.wait_for(store.started.wait(), timeout=4)
        with pytest.raises(LeaseConflict):
            await supervisor.capture(session, creator, source, start_ms=0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert store.events[-1] == "FAILED"
        assert not await asyncio.to_thread(lambda: list(tmp_path.glob("*/manifest.json")))
        store.block = False
        await supervisor.capture(session, creator, source, start_ms=0)
        assert store.events[-1] == "RECONNECT_WAIT"

    asyncio.run(run())


def test_corrupt_input_never_seals(tmp_path: Path) -> None:
    store = Store()
    supervisor = RecorderSupervisor(tmp_path, store)
    session = Session(uuid4(), datetime.now(UTC))
    with pytest.raises(RuntimeError, match="录制失败"):
        asyncio.run(supervisor.capture(session, uuid4(), b"G" * 188, start_ms=0))
    assert store.events[-1] == "FAILED"
    assert not list(tmp_path.glob("*/manifest.json"))


def test_child_holds_lock_after_parent_closes_fd(tmp_path: Path) -> None:
    from finintel.recording.supervisor import _claim

    creator = uuid4()
    with _claim(tmp_path, creator) as (fd, identity):
        child = subprocess.Popen(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "mpegts",
                "-i",
                "pipe:0",
                "-f",
                "null",
                "-",
            ],
            pass_fds=(fd,),
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    try:
        with pytest.raises(LeaseConflict), _claim(tmp_path, creator):
            pytest.fail("不应接管仍存活的子进程")
    finally:
        child.communicate(timeout=5)
    with _claim(tmp_path, creator) as (_, recovered):
        assert identity == recovered


def test_lost_lease_does_not_publish(tmp_path: Path, source: bytes) -> None:
    class LostStore(Store):
        async def update(
            self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
        ) -> None:
            raise LeaseConflict("录制租约已失效")

    supervisor = RecorderSupervisor(tmp_path, LostStore())
    with pytest.raises(LeaseConflict, match="已失效"):
        asyncio.run(
            supervisor.capture(Session(uuid4(), datetime.now(UTC)), uuid4(), source, start_ms=0)
        )
    assert not list(tmp_path.glob("*/manifest.json"))


def test_five_creators_independent(tmp_path: Path, source: bytes) -> None:
    async def run() -> None:
        supervisor = RecorderSupervisor(tmp_path, Store())
        results = await asyncio.gather(
            *(
                supervisor.capture(Session(uuid4(), datetime.now(UTC)), uuid4(), source, start_ms=0)
                for _ in range(5)
            )
        )
        assert len({result.run_id for result in results}) == 5
        assert len({result.videos[0].path for result in results}) == 5
        assert all(len(result.spools) == 2 for result in results)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("raw", "return_code", "early", "expected"),
    [
        (b"No space left on device", 1, False, "STORAGE"),
        (b"Permission denied", 1, False, "OUTPUT_PERMISSION"),
        (b"Non monotonically increasing dts to muxer", -1, False, "TIMESTAMP"),
        (b"Invalid data found when processing input", 1, False, "INPUT"),
        (b"could not find codec parameters", 1, False, "FORMAT"),
        (b"", 0, True, "EARLY_EXIT"),
        (b"", -9, False, "SIGNAL"),
        (b"", 77, False, "EXIT"),
    ],
)
def test_ffmpeg_failure_is_reduced_to_a_fixed_code(
    raw: bytes, return_code: int, early: bool, expected: str
) -> None:
    assert ffmpeg_failure_code(raw, return_code, early_exit=early) == expected
