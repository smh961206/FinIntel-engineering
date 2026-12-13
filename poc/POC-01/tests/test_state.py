from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from finintel_poc01.models import ProcessIdentity, SegmentRow
from finintel_poc01.state import StateStore


class StateStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="poc01-state-")
        self.store = StateStore(Path(self.temporary.name) / "state.sqlite")
        self.store.initialize()
        self.store.create_session(
            "session-1",
            "ch01",
            "2026-12-13T00:00:00.000+00:00",
            145.0,
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_run_process_segment_and_gap_round_trip(self) -> None:
        first = self.store.create_run("session-1", Path(self.temporary.name) / "run-0")
        second = self.store.create_run("session-1", Path(self.temporary.name) / "run-1")
        process_id = self.store.add_process(
            str(first["id"]),
            "video",
            ProcessIdentity(pid=123, pgid=123, started_epoch=1.0, marker="run-0"),
        )
        self.store.finish_process(process_id, "EXITED")
        segment = SegmentRow(
            path=str(Path(self.temporary.name) / "segment.mkv"),
            relative_start_s=0.0,
            relative_end_s=60.0,
            absolute_start_s=10.0,
            duration_s=60.0,
            size_bytes=100,
            sha256="a" * 64,
            status="VERIFIED",
            keyframe_start=True,
        )
        self.store.upsert_segment("session-1", str(first["id"]), "video", 0, segment)
        self.store.add_gap(
            "session-1",
            str(first["id"]),
            str(second["id"]),
            None,
            None,
            60.0,
            70.0,
            "NETWORK_DOWN",
            "measured_source_pts",
        )
        snapshot = self.store.snapshot()
        self.assertEqual(len(snapshot["runs"]), 2)
        self.assertEqual(len(snapshot["segments"]), 1)
        self.assertEqual(len(snapshot["gaps"]), 1)
        self.assertEqual(snapshot["gaps"][0]["duration_s"], 10.0)

    def test_active_processes_are_session_scoped(self) -> None:
        run = self.store.create_run("session-1", Path(self.temporary.name) / "run-0")
        self.store.add_process(
            str(run["id"]),
            "video",
            ProcessIdentity(pid=321, pgid=321, started_epoch=1.0, marker="run-0"),
        )
        self.assertEqual(len(self.store.active_processes("session-1")), 1)
        self.assertEqual(self.store.active_processes("session-2"), [])


if __name__ == "__main__":
    unittest.main()
