"""只核验已提交的合成前缀。"""

from pathlib import Path
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.lease import Ticket
from finintel.recording.reconcile import verify_prefix
from finintel.recording.rolling import RollingIndex


def test_no_checkpoint(tmp_path: Path) -> None:
    run = RecordingRun(process_info={"synthetic": True})
    assert verify_prefix(tmp_path, run) == "FAILED"
    run.process_info["manifest"] = "manifest.json"
    with pytest.raises(ValueError, match="不全"):
        verify_prefix(tmp_path, run)


def test_bind_checkpoint(tmp_path: Path) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    for i in range(6):
        (folder / f"spool-{i:06d}.ts").write_bytes(b"test")
    (folder / "spool.csv").write_text("".join(f"spool-{i:06d}.ts,{i},{i + 1}\n" for i in range(5)))
    prefix = RollingIndex(folder, ticket, 100).checkpoint()
    assert prefix
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=ticket.fence,
        state="RECORDING",
        process_info={**prefix, "start_ms": 100, "synthetic": True},
    )
    assert verify_prefix(tmp_path, run) == "INTERRUPTED"
    run.fence += 1
    with pytest.raises(ValueError, match="归属"):
        verify_prefix(tmp_path, run)
    run.fence -= 1
    run.process_info["last_end_ms"] = 5300
    with pytest.raises(ValueError, match="终点"):
        verify_prefix(tmp_path, run)
    run.process_info["last_end_ms"] = 5100
    (folder / "spool-000002.ts").write_bytes(b"fake")
    with pytest.raises(ValueError, match="摘要"):
        verify_prefix(tmp_path, run)
    (folder / "rolling-000001.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="清单摘要"):
        verify_prefix(tmp_path, run)
