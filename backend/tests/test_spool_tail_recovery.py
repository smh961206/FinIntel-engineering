"""换线后已关闭 TS 尾段恢复的独立边界。"""

from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording import spool_recovery
from finintel.recording.lease import Video
from finintel.recording.supervisor import Segment


def test_interrupted_before_first_checkpoint_recovers_verified_closed_spool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = RecordingRun(
        id=uuid4(),
        state="INTERRUPTED",
        ended_at=datetime.now(UTC),
        process_info={
            "synthetic": False,
            "continuous": True,
            "auto_identity": "fixture",
            "stop_reason": "FAILURE",
            "recoverable_failure": "SpoolTimelineError",
            "start_ms": 0,
        },
    )
    folder = tmp_path / run.id.hex
    folder.mkdir()
    (folder / "spool.csv").write_text("spool-000000.ts,0,6\n")
    piece = Segment(folder / "spool-000000.ts", 0, 6000)
    verified = Video("video-999999.mkv", "a" * 64, 10, 0, 6000)
    monkeypatch.setattr(spool_recovery, "verified_short_spool", lambda *args: ((piece,), "b" * 64))
    monkeypatch.setattr(spool_recovery, "_remux", lambda *args: verified)
    assert spool_recovery.recover_published_spool(tmp_path, run) == (verified, "b" * 64)
    run.process_info = {**run.process_info, "recoverable_failure": "RecorderProcessFailed"}
    assert spool_recovery.recover_published_spool(tmp_path, run) is None


def test_closed_ts_tail_uses_only_verified_published_prefix_and_closed_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = uuid4()
    folder = tmp_path / run_id.hex
    folder.mkdir()
    (folder / "spool.csv").write_text("fixture\n")
    pieces: list[Segment] = []
    for index in range(33):
        path = folder / f"spool-{index:06d}.ts"
        path.write_bytes(f"fixture-{index}".encode())
        start = (
            180474
            if index == 30
            else 186976
            if index == 31
            else 193480
            if index == 32
            else index * 6000
        )
        end = {30: 186946, 31: 193504, 32: 199594}.get(index, start + 6000)
        if index == 29:
            start, end = 176136, 180444
        pieces.append(Segment(path, start, end))

    def digest(index: int) -> str:
        return sha256(pieces[index].path.read_bytes()).hexdigest()

    run = RecordingRun(
        id=run_id,
        session_id=uuid4(),
        run_no=1,
        fence=1,
        state="INTERRUPTED",
        started_at=datetime.now(UTC),
        ended_at=datetime.now(UTC),
        process_info={
            "synthetic": False,
            "continuous": True,
            "tail_unverified": True,
            "recoverable_failure": "SpoolTimelineError",
            "start_ms": 0,
            "audio_batches": 6,
            "last_end_ms": 180444,
            "hls_tail": [
                [180474, 186946, pieces[30].path.stat().st_size, digest(30)],
                [186976, 193504, pieces[31].path.stat().st_size, digest(31)],
            ],
        },
    )
    videos = (
        Video("video-000000.mkv", "0" * 64, 1, 0, 61255),
        Video("video-000001.mkv", "0" * 64, 1, 61272, 121933),
        Video("video-000002.mkv", "0" * 64, 1, 121964, 180444),
    )
    monkeypatch.setattr(spool_recovery, "_sealed", lambda *args, **kwargs: tuple(pieces))

    def remux(
        target: Path,
        selected: tuple[Segment, ...],
        offset: int,
        *,
        start_ms: int | None = None,
        target_name: str = "unused",
    ) -> Video:
        assert target == folder
        assert [piece.path.name for piece in selected] == [
            "spool-000030.ts",
            "spool-000031.ts",
            "spool-000032.ts",
        ]
        assert offset == 0
        assert start_ms == 180474
        assert target_name == "recovered-tail-000003.mkv"
        return Video(target_name, "a" * 64, 123, 180474, 199594)

    monkeypatch.setattr(spool_recovery, "_remux", remux)
    recovered = spool_recovery.recover_closed_ts_tail(tmp_path, run, videos)
    assert recovered == Video("recovered-tail-000003.mkv", "a" * 64, 123, 180474, 199594)

    run.process_info = {
        **run.process_info,
        "hls_tail": [[180474, 186946, pieces[30].path.stat().st_size, "b" * 64]],
    }
    with pytest.raises(ValueError, match="已公布 TS 尾片不一致"):
        spool_recovery.recover_closed_ts_tail(tmp_path, run, videos)
