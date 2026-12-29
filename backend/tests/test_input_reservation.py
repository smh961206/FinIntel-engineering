"""缺失 CSV 的封存预约。仅使用临时原件、伪造工作器与内存中的 ORM 对象。"""

import asyncio
import errno
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from finintel.db.models import RecordingGap, RecordingRun
from finintel.recording import deferred_archive, supervisor
from finintel.recording.archive_check import check_deferred_corrections
from finintel.recording.continuous_processor import Processor
from finintel.recording.deferred_gap import corrected_successor
from finintel.recording.input_journal import InputEvidence, InputJournal, verify_closed_marker
from finintel.recording.input_reservation import input_boundary, valid_reservation
from finintel.recording.lease import LeaseConflict, Ticket
from finintel.recording.online_replay import OnlineReplay
from finintel.recording.retry import stable_run
from finintel.recording.rolling import RollingIndex, SpoolTimelineError
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream
from finintel.runtime.models import LivePayload

HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def _audio(stamp: int) -> bytes:
    payload = b"\xaf\x01sample"
    header = b"\x08" + len(payload).to_bytes(3, "big") + stamp.to_bytes(3, "big") + bytes(4)
    return header + payload + (len(payload) + 11).to_bytes(4, "big")


def _info() -> dict[str, Any]:
    return {
        "start_ms": 17_037,
        "input_capture": InputEvidence(8_084_256, "a" * 64, "b" * 64).metadata(),
        "input_timing": {"media_count": 2031, "receipt_ms": 58358, "idle_ms": 8021},
        "input_elapsed_ms": 54_012,
        "media_started": True,
        "last_end_ms": 17_037 + 30_000,
        "hls_tail": [
            [47037, 53037, 7800, "f" * 64],
            [53037, 59037, 8000, "e" * 64],
            [59037, 67034, 7600, "d" * 64],
        ],
    }


def test_long_closed_part_needs_independent_ingress_clock_before_handoff() -> None:
    info = _info()
    info["hls_tail"] = [[47037, 80037, 7800, "f" * 64]]
    with pytest.raises(ValueError, match="直播尾片"):
        input_boundary(info)
    info["input_elapsed_ms"] = 64000
    reservation = input_boundary(info)
    assert reservation["published_end_ms"] == 80037
    assert reservation["end_ms"] == 17037 + 64000 + 8021
    assert valid_reservation(info, reservation)
    info.update(input_elapsed_ms=500000, hls_tail=[[47037, 510000, 7800, "f" * 64]])
    with pytest.raises(ValueError, match="直播尾片"):
        input_boundary(info)


def test_reservation_uses_full_ingress_and_never_counts_old_prefix_as_finished() -> None:
    info = _info()
    reservation = input_boundary(info)
    assert reservation["kind"] == "INPUT_V1"
    assert reservation["published_end_ms"] == info["start_ms"] + 49_997
    assert reservation["end_ms"] == info["start_ms"] + 58_358 + 8_021
    assert "video_csv_sha256" not in reservation
    assert info == _info()
    assert valid_reservation(info, reservation)
    assert not valid_reservation(info, {**reservation, "end_ms": 67_034})
    assert not valid_reservation(info, {**reservation, "kind": "UNKNOWN"})
    assert not valid_reservation({**info, "input_elapsed_ms": 56_000}, reservation)
    csv = {"video_csv_sha256": "f" * 64, "input": info["input_capture"], "end_ms": 67_034}
    assert valid_reservation(info, csv)
    assert not valid_reservation(info, {**csv, "video_csv_sha256": ""})


@pytest.mark.parametrize(
    "change",
    [
        {"input_capture": None},
        {
            "input_capture": InputEvidence(
                99, "a" * 64, "b" * 64, "capture-prefix-99.flv"
            ).metadata()
        },
        {"input_timing": {"media_count": 1, "receipt_ms": 120, "idle_ms": 10}},
        {"input_elapsed_ms": 0},
        {"input_elapsed_ms": True},
        {"input_elapsed_ms": 2**32},
        {"hls_tail": [[47037, 56000, 1, "untrusted"]]},
        {"media_started": False},
    ],
)
def test_incomplete_or_damaged_ingress_rejects_approximate_handoff(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"原件预约|原始直播输入证据"):
        input_boundary({**_info(), **change})


@pytest.mark.parametrize(
    ("name", "fmt"), [("capture-input.ts", "mpegts"), ("capture-input.mp4", "mp4")]
)
def test_hls_uses_only_delivered_segments_in_this_run(name: str, fmt: str) -> None:
    info = {
        "start_ms": 500,
        "input_capture": InputEvidence(1024, "a" * 64, "b" * 64, name, (), fmt).metadata(),
        "media_started": True,
        "input_timing": {"media_count": 2, "receipt_ms": 27, "idle_ms": 0},
        "hls_boundary": {
            "format": fmt,
            "first_sequence": 1501,
            "next_sequence": 1503,
            "media_duration_ms": 11_997,
        },
    }
    assert input_boundary(info)["end_ms"] == 12_497
    hls = info["hls_boundary"]
    assert isinstance(hls, dict)
    hls["next_sequence"] = 1504
    with pytest.raises(ValueError, match="序号"):
        input_boundary(info)
    hls["next_sequence"] = 1503
    hls.pop("media_duration_ms")
    with pytest.raises(ValueError, match="跨度"):
        input_boundary(info)


def test_failed_replay_leaves_old_csv_and_unpublished_media_in_place(tmp_path: Path) -> None:
    csv = tmp_path / "video.csv"
    csv.write_text("video-000000.mkv,0,53.132\n")
    media = tmp_path / "video-000000.mkv"
    media.write_bytes(b"old")
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, True)
    replay = OnlineReplay(RollingIndex(tmp_path, ticket, 0))
    try:
        assert not replay.sync()
        with pytest.raises(SpoolTimelineError):
            replay.sync(final=True)
    finally:
        replay.close()
    assert csv.read_text() == "video-000000.mkv,0,53.132\n"
    assert media.read_bytes() == b"old"


@pytest.mark.parametrize("trailing", [b"", b"\x08\x00"])
def test_journal_boundary_requires_complete_tags_and_owned_original(
    tmp_path: Path, trailing: bytes
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield HEADER + _audio(0)
        yield _audio(128) + trailing

    async def exercise() -> None:
        with InputJournal(tmp_path, max_bytes=2048, reserve_bytes=0, part_bytes=40) as journal:
            assert journal.closed_timing() is None
            await journal.capture(chunks())
            proof = await journal.evidence("test", "session", 5)
            timing = journal.closed_timing()
            if trailing:
                assert timing is None
            else:
                assert timing
                assert timing["media_count"] == 2
        verify_closed_marker(tmp_path, run="test", session="session", fence=5, evidence=proof)
        with pytest.raises(ValueError, match="清单证据不符"):
            verify_closed_marker(tmp_path, run="test", session="session", fence=4, evidence=proof)
        proof.paths(tmp_path)[-1].write_bytes(b"")
        with pytest.raises(ValueError, match="输入证据不符"):
            verify_closed_marker(tmp_path, run="test", session="session", fence=5, evidence=proof)

    asyncio.run(exercise())


def test_missing_csv_releases_claim_without_inline_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Store:
        defer_archive = True

        def __init__(self) -> None:
            self.info: dict[str, Any] = {}
            self.reserved = False

        async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
            self.info.update(info)
            return Ticket(creator_id, session_id, uuid4(), 1, 9, True)

        async def update(
            self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
        ) -> None:
            assert not terminal
            self.info.update(info)

        async def reserve_deferred(self, ticket: Ticket, value: dict[str, Any]) -> bool:
            assert value == {"kind": "INPUT_V1", "input": self.info["input_capture"]}
            assert input_boundary(self.info)["end_ms"] >= 200
            self.reserved = True
            return True

    async def fail(*args: object) -> None:
        raise OSError(errno.EAGAIN, "模拟派生不可用")

    async def chunks() -> AsyncIterator[bytes]:
        yield HEADER + _audio(0) + _audio(200)

    async def prepare(ticket: Ticket) -> None:
        pass

    def inline(*args: object) -> None:
        pytest.fail("持有旧租约时不应重放原件")

    monkeypatch.setattr(Processor, "start", fail)
    monkeypatch.setattr(supervisor, "recover_input", inline)
    store = Store()
    result = asyncio.run(
        RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), True),
            start_ms=0,
            before_start=prepare,
        )
    )
    assert store.reserved
    assert not result.videos
    assert result.session.last_end_ms is None


@pytest.mark.parametrize("stage", ["RESERVE", "INLINE", "DEFERRED"])
def test_archive_fallback_identifies_probe_timeout_without_revealing_command(
    tmp_path: Path, stage: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from finintel.recording import input_recovery

    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, True)
    folder = tmp_path / ticket.run_id.hex
    raw = HEADER + _audio(0) + _audio(200)

    async def chunks() -> AsyncIterator[bytes]:
        yield raw

    async def record(*args: object) -> tuple[InputEvidence, bool]:
        with InputJournal(folder, max_bytes=2048, reserve_bytes=0) as journal:
            await journal.capture(chunks())
            proof = await journal.evidence(str(ticket.run_id), str(ticket.session_id), ticket.fence)
        return proof, False

    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(
            ["ffprobe", "private-media-path"], 3, stderr=b"private-data"
        )

    recover = MagicMock(side_effect=ValueError("恢复证据不足"))
    monkeypatch.setattr(supervisor, "recover_input", recover)
    monkeypatch.setattr(input_recovery, "recover_input", recover)
    monkeypatch.setattr(supervisor, "_prepare_manifest", timeout)
    if stage == "DEFERRED":
        folder.mkdir()
        proof, _ = asyncio.run(record())
        boundary = {"video_csv_sha256": "a" * 64, "input": proof.metadata(), "end_ms": 200}
        monkeypatch.setattr(deferred_archive, "deferred_boundary", lambda *_: boundary)
        run = RecordingRun(
            id=ticket.run_id,
            session_id=ticket.session_id,
            run_no=1,
            fence=ticket.fence,
            state="STOPPED",
            started_at=datetime.now(UTC),
            process_info={
                "start_ms": 0,
                "input_capture": proof.metadata(),
                "deferred_archive": boundary,
            },
        )
        with pytest.raises(ValueError, match="恢复证据不足"):
            deferred_archive._prepare(folder, run, ticket, 0)
    else:
        store = MagicMock(defer_archive=stage == "RESERVE")
        store.acquire = AsyncMock(return_value=ticket)
        store.update = AsyncMock()
        store.reserve_deferred = AsyncMock(return_value=True)
        recorder = RecorderSupervisor(tmp_path, store)
        monkeypatch.setattr(recorder, "_record", record)
        monkeypatch.setattr(deferred_archive, "deferred_boundary", timeout)
        capture = recorder.capture(
            Session(ticket.session_id, datetime.now(UTC)),
            ticket.creator_id,
            TrialStream(chunks(), True),
            start_ms=0,
            before_start=AsyncMock(),
        )
        if stage == "RESERVE":
            result = asyncio.run(capture)
            assert not result.videos
            assert not result.spools
            store.reserve_deferred.assert_awaited_once()
            assert store.reserve_deferred.await_args.args[1]["kind"] == "INPUT_V1"
            assert "elapsed_ms=" in caplog.text
        else:
            with pytest.raises(ValueError, match="恢复证据不足"):
                asyncio.run(capture)
            store.reserve_deferred.assert_not_awaited()
    assert recover.call_count == (0 if stage == "RESERVE" else 1)
    assert (folder / "capture-input.flv").read_bytes() == raw
    assert not (folder / "manifest.json").exists()
    assert f"run={ticket.run_id} stage={stage} type=TimeoutExpired" in caplog.text
    assert "private-" not in caplog.text


def _successor(start: int) -> tuple[RecordingRun, RecordingRun, list[RecordingGap]]:
    sid = uuid4()
    prior = RecordingRun(
        id=uuid4(),
        session_id=sid,
        fence=10,
        run_no=1,
        process_info={"deferred_archive": {"end_ms": 6000}},
    )
    gaps = (
        [
            {
                "reason": "DISCONNECT",
                "precision": "WALL_CLOCK_ESTIMATE",
                "start_ms": 6000,
                "end_ms": start,
            }
        ]
        if start > 6000
        else []
    )
    later = RecordingRun(
        session_id=sid,
        state="STOPPED",
        fence=11,
        run_no=2,
        ended_at=datetime.now(UTC),
        process_info={
            "continued_from": str(prior.id),
            "previous_end_ms": 6000,
            "start_ms": start,
            "gap_reason": "DISCONNECT",
            "gap_precision": "WALL_CLOCK_ESTIMATE",
            "gaps": gaps,
        },
    )
    return prior, later, [RecordingGap(session_id=sid, **gap) for gap in gaps]


@pytest.mark.parametrize(("start", "end"), [(7000, 5000), (7000, 6900), (7000, 7000), (6000, 5800)])
def test_only_estimated_handoff_is_corrected(start: int, end: int) -> None:
    prior, later, gaps = _successor(start)
    meta = corrected_successor(prior, later, end, gaps)
    assert meta["start_ms"] == start
    assert meta["previous_end_ms"] == end
    assert meta["previous_input_reserved_ms"] == 6000
    assert [g["start_ms"] for g in meta["gaps"]] == ([end] if end < start else [])
    assert later.process_info["previous_end_ms"] == 6000


@pytest.mark.parametrize("case", ["cross", "active", "fence", "prior", "precision", "duplicate"])
def test_handoff_refuses_ambiguous_or_overlapping_registration(case: str) -> None:
    prior, later, gaps = _successor(7000)
    if case == "active":
        later.ended_at = None
    if case == "fence":
        later.fence = prior.fence
    if case == "prior":
        later.process_info["continued_from"] = str(uuid4())
    if case == "precision":
        gaps[0].precision = "PTS"
    if case == "duplicate":
        gaps.append(gaps[0])
    with pytest.raises(LeaseConflict):
        corrected_successor(prior, later, 7001 if case == "cross" else 5800, gaps)


def test_deferred_registration_does_not_retroactively_reset_retry() -> None:
    run = RecordingRun(
        state="STOPPED",
        process_info={
            "retry_policy": "douyin_enter_v1",
            "media_started": True,
            "start_ms": 1000,
            "last_end_ms": 400000,
            "gaps": [],
        },
    )
    assert stable_run(run)
    run.process_info["stable_at_handoff"] = False
    assert not stable_run(run)


def test_closed_session_corrections_require_ordered_exact_deltas() -> None:
    original = LivePayload(
        session_id=uuid4(), recording_state="STOPPED", session_state="CLOSED", recorded_ms=0
    )
    first = original.model_copy(update={"recorded_ms": 3456})
    second = original.model_copy(update={"recorded_ms": 9000})
    updates = [(111, first), (213, second)]
    assert check_deferred_corrections([original], updates, {111: 3456, 213: 5544}, 0) == [second]
    for invalid in [updates[:1], updates[::-1], updates * 2]:
        with pytest.raises(ValueError, match="补登记"):
            check_deferred_corrections([original], invalid, {111: 3456, 213: 5544}, 0)


def test_background_failure_backs_off_without_holding_other_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale, other = uuid4(), uuid4()
    database = MagicMock()
    db = database.session.return_value.__aenter__.return_value
    db.scalars = AsyncMock(return_value=[stale, other])
    finalize = AsyncMock(side_effect=[ValueError("损坏"), None, None])
    monkeypatch.setattr(deferred_archive, "finalize_deferred", finalize)
    retries: dict[UUID, tuple[int, float]] = {}
    for _ in range(2):
        asyncio.run(deferred_archive.reconcile_deferred(database, tmp_path, retries=retries))
    assert [call.args[2] for call in finalize.await_args_list] == [stale, other, other]
    assert retries[stale][0] == 1


def test_raw_replay_accepts_rebased_timeline_before_the_end_of_the_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finintel.recording import input_recovery
    from finintel.recording.lease import Video
    from finintel.recording.supervisor import Capture

    # 上一场视频回拨 1099ms，音频尾比视频晚 38ms。保留全部标签时派生向后平移
    # 1138ms。收件跨度、等待配置变更及重试的耗时不能作为重放成功的下限。
    info = _info()
    info.pop("last_end_ms")
    info.pop("hls_tail")
    info["previous_end_ms"] = 16_281
    info["deferred_archive"] = input_boundary(info)
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 2, 3, True)
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        run_no=ticket.run_no,
        fence=ticket.fence,
        state="STOPPED",
        started_at=datetime.now(UTC),
        process_info=info,
    )
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    actual = info["start_ms"] + info["input_elapsed_ms"] + 1099 + 38 + 1
    assert actual < info["deferred_archive"]["end_ms"]

    def replay(*args: Any) -> tuple[Capture, tuple[Video, ...], dict[str, object]]:
        result = Capture(ticket.run_id, args[2], (), (), ())
        video = Video("recovered-tail-000000.mkv", "a" * 64, 1000, info["start_ms"], actual)
        return result, (video,), {"videos": []}

    monkeypatch.setattr(input_recovery, "recover_input", replay)
    _, videos, _, digest = deferred_archive._prepare(folder, run, ticket, 0)
    assert videos[-1].end_ms == actual
    # 清单已发布、登记前崩溃，重跑必须得到同一清单。
    assert deferred_archive._prepare(folder, run, ticket, 0)[3] == digest
    actual = info["start_ms"] + 49_997
    with pytest.raises(ValueError, match="尾段"):
        deferred_archive._prepare(folder, run, ticket, 0)


def test_flv_backlog_is_not_counted_twice_and_old_evidence_remains_valid() -> None:
    info = {
        **_info(),
        "start_ms": 0,
        "input_elapsed_ms": 360304,
        "last_end_ms": 360001,
        "hls_tail": [],
        "input_timing": {"media_count": 25898, "receipt_ms": 376035, "idle_ms": 21803},
    }
    old = input_boundary(info)
    assert old["end_ms"] == 397838
    assert valid_reservation(info, old)
    updated = {**info, "flv_boundary_clock": "media_v2"}
    new = input_boundary(updated)
    assert new["end_ms"] == 382107
    assert valid_reservation(updated, new)
    assert not valid_reservation(updated, old)
