from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from finintel.db.models import LiveSession, RecordingRun
from finintel.recording.flv_retry import RecordingBusy, eligible
from finintel.recording.lease import Video
from finintel.recording.media_discontinuity import media_gap_evidence
from finintel.recording.supervisor import verify_closed_videos


def test_only_interrupted_automatic_closed_flv_is_eligible() -> None:
    now = datetime.now(UTC)
    live = LiveSession(id=uuid4(), state="CLOSED", platform_state="OFFLINE", ended_at=now)
    info = dict(
        continuous=True,
        synthetic=False,
        auto_identity="fixture",
        input_protocol="FLV",
        stop_error_stage="FINALIZE",
        stop_error_type="FlvContinuityError",
        input_capture={"format": "flv"},
    )
    run = RecordingRun(session_id=live.id, state="INTERRUPTED", ended_at=now, process_info=info)
    assert eligible(live, run)
    for change in (
        {"manual_stop": True},
        {"synthetic": True},
        {"input_protocol": "HLS"},
        {"stop_error_type": "TimeoutExpired"},
        {"recovered_video_end_ms": 12},
        {"stop_error_stage": "CAPTURE"},
        {"deferred_archive": {"kind": "source"}},
        {"auto_identity": None},
        {"input_capture": None},
    ):
        run.process_info = {**info, **change}
        assert not eligible(live, run)
    run.process_info = info
    live.state = "SUSPECT_END"
    assert not eligible(live, run)
    live.state = "CLOSED"
    run.session_id = uuid4()
    assert not eligible(live, run)


def test_new_protection_interrupts_before_decode_or_gap_probe(tmp_path: Path) -> None:
    check = Mock(side_effect=RecordingBusy("另一个账号开播"))
    (tmp_path / "video.csv").write_text("video-000000.mkv,0,10\n")
    video = Video("video-000000.mkv", "digest", 1, 0, 10000)
    with (
        patch("finintel.recording.supervisor._sealed", return_value=[video]),
        patch("subprocess.run") as decoder,
    ):
        with pytest.raises(RecordingBusy):
            verify_closed_videos(tmp_path, 0, check_idle=check)
        with pytest.raises(RecordingBusy):
            media_gap_evidence(tmp_path, [video], 0, {}, check_idle=check)
        decoder.assert_not_called()


@pytest.mark.parametrize("end", [None, 0, -1, False, "42", 42.0])
def test_invalid_recovered_extent_stops_before_reading_media(tmp_path: Path, end: object) -> None:
    from finintel.recording.tail import verify_tail

    run = RecordingRun(id=uuid4(), process_info={"recovered_video_end_ms": end})
    with pytest.raises(ValueError, match="录像恢复终点无效"):
        verify_tail(tmp_path, run)


def test_empty_last_video_can_only_be_excluded_from_exact_verified_prefix(tmp_path: Path) -> None:
    import hashlib

    from finintel.recording.rolling import sealed_digest
    from finintel.recording.supervisor import DamagedFinalVideo

    one = tmp_path / "video-000000.mkv"
    two = tmp_path / "video-000001.mkv"
    one.write_bytes(b"first")
    two.touch()
    (tmp_path / "video.csv").write_text(one.name + ",0,5\n" + two.name + ",5,9\n")
    first = Video(one.name, sealed_digest(one), 5, 0, 5000)
    with patch("finintel.recording.supervisor._decode_closed_segment") as verify:
        with pytest.raises(ValueError, match="封存片清单不一致"):
            verify_closed_videos(tmp_path, 0)
        with pytest.raises(DamagedFinalVideo) as exc:
            verify_closed_videos(tmp_path, 0, published_prefix=(first,))
        assert exc.value.tail_digest == hashlib.sha256(b"").hexdigest()
        verify.assert_called_once()
        with pytest.raises(ValueError, match="录像片为空"):
            verify_closed_videos(
                tmp_path, 0, published_prefix=(Video(one.name, "changed", 5, 0, 5000),)
            )
        two.unlink()
        two.symlink_to(one)
        with pytest.raises(ValueError, match="普通文件"):
            verify_closed_videos(tmp_path, 0, published_prefix=(first,))
        one.write_bytes(b"")
        with pytest.raises(ValueError, match="封存片清单不一致"):
            verify_closed_videos(tmp_path, 0, published_prefix=(first,))


def test_retry_snapshot_changes_bounded_and_yields_to_other_accounts(tmp_path: Path) -> None:
    import asyncio
    import subprocess
    from unittest.mock import AsyncMock, MagicMock
    from uuid import UUID

    from finintel.recording.flv_retry import RecoveryEvidenceChanged, retry_closed_flv

    database = MagicMock()
    db = database.session.return_value.__aenter__.return_value
    runs = [RecordingRun(id=uuid4()), RecordingRun(id=uuid4())]
    rows = MagicMock()
    rows.all.return_value = [(Mock(), r) for r in runs]
    db.execute = AsyncMock(return_value=rows)
    tried: set[UUID] = set()
    retries: dict[UUID, tuple[int, float]] = {}

    async def exercise() -> None:
        with (
            patch("finintel.recording.flv_retry.eligible", return_value=True),
            patch("finintel.recording.flv_retry.time") as clock,
            patch(
                "finintel.recording.reconcile.recover_real_prefix",
                side_effect=[
                    RecoveryEvidenceChanged(),
                    ValueError(),
                    RecordingBusy(),
                    subprocess.TimeoutExpired("probe", 1),
                    TimeoutError(),
                ],
            ) as recover,
        ):

            async def scan(t: int) -> None:
                clock.monotonic.return_value = t
                await retry_closed_flv(database, tmp_path, tried, retries)

            await scan(0)
            assert retries[runs[0].id] == (1, 60)
            await scan(15)
            assert tried == {runs[1].id}
            await scan(59)
            assert recover.await_count == 2
            await scan(60)
            assert retries[runs[0].id] == (1, 60)
            await scan(75)
            assert retries[runs[0].id] == (2, 375)
            await scan(374)
            assert recover.await_count == 4
            await scan(375)
            await scan(900)
            assert tried == {r.id for r in runs}
            assert not retries
            assert recover.await_count == 5

    asyncio.run(exercise())
