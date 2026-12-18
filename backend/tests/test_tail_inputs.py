"""滚动前缀只恢复有后继片且不超过可信终点的已关闭录像。"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.lease import Ticket
from finintel.recording.rolling import RollingIndex
from finintel.recording.tail import verify_tail


def test_rolling_video(tmp_path: Path) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 2, 5)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    for i in range(6):
        (folder / f"spool-{i:06d}.ts").write_bytes(b"test")
    (folder / "spool.csv").write_text("".join(f"spool-{i:06d}.ts,{i},{i + 1}\n" for i in range(5)))
    (folder / "video.csv").write_text("video-000000.mkv,0,4\nvideo-000001.mkv,4,6\n")
    first = folder / "video-000000.mkv"
    first.write_bytes(b"video")
    (folder / "video-000001.mkv").write_bytes(b"next")
    (folder / "video-000002.mkv").write_bytes(b"tail")
    prefix = RollingIndex(folder, ticket, 1000).checkpoint()
    assert prefix
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        run_no=2,
        started_at=datetime.now(UTC),
        process_info={
            **prefix,
            "previous_end_ms": 500,
            "start_ms": 1000,
            "gap_reason": "DISCONNECT",
        },
    )
    tail = verify_tail(tmp_path, run)
    assert not tail.final
    assert [v.end_ms for v in tail.videos] == [5000]
    assert tail.gaps == [
        {"start_ms": 500, "end_ms": 1000, "reason": "DISCONNECT", "precision": "PTS"}
    ]
    first.write_bytes(b"other")
    with pytest.raises(ValueError, match="摘要"):
        verify_tail(tmp_path, run)
    run.process_info.pop("sealed_videos")
    assert not verify_tail(tmp_path, run).videos
