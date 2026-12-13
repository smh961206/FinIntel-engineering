from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from finintel_poc01.manifest import compare_manifest_to_state, write_manifest
from finintel_poc01.models import SegmentRow, runtime_epoch
from finintel_poc01.state import StateStore


class ManifestTests(unittest.TestCase):
    def test_manifest_round_trip_and_missing_file_detection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc01-manifest-") as temporary:
            root = Path(temporary)
            store = StateStore(root / "state.sqlite")
            store.initialize()
            store.create_session(
                "session-1",
                "ch01",
                "2026-12-13T00:00:00.000+00:00",
                requested_duration_s=60,
            )
            run = store.create_run("session-1", root / "run-0")
            media_path = root / "run-0" / "video-00000.mkv"
            media_path.write_bytes(b"sealed-test-media")
            store.upsert_segment(
                "session-1",
                str(run["id"]),
                "video",
                0,
                SegmentRow(
                    path=str(media_path),
                    relative_start_s=0,
                    relative_end_s=60,
                    absolute_start_s=1.4,
                    duration_s=60,
                    size_bytes=media_path.stat().st_size,
                    sha256="a" * 64,
                    status="VERIFIED",
                    keyframe_start=True,
                ),
            )
            manifest_path = root / "manifest.json"
            payload = write_manifest(store, "session-1", manifest_path)
            self.assertTrue(manifest_path.exists())
            self.assertEqual(payload["sealed_file_count"], 1)
            comparison = compare_manifest_to_state(store, "session-1", manifest_path)
            self.assertTrue(comparison["manifest_existed"])
            self.assertEqual(comparison["missing_from_disk"], [])
            self.assertEqual(comparison["missing_from_manifest"], [])

    def test_runtime_epoch_is_non_empty(self) -> None:
        value = runtime_epoch()
        self.assertIn(":", value)
        self.assertGreater(len(value), 5)


if __name__ == "__main__":
    unittest.main()
