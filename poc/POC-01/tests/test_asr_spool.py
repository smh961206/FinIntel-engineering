from __future__ import annotations

import json
import tempfile
import unittest
import wave
from pathlib import Path

from finintel_poc01.asr_spool import AudioTaskSpool


class AudioTaskSpoolTests(unittest.TestCase):
    def test_stable_wav_becomes_simulated_task_without_provider_call(self) -> None:
        with tempfile.TemporaryDirectory(prefix="poc01-spool-") as temporary:
            root = Path(temporary)
            audio_path = root / "audio-00000.wav"
            with wave.open(str(audio_path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(16000)
                handle.writeframes(b"\x00\x00" * 1600)
            spool = AudioTaskSpool(
                watch_dir=root,
                spool_dir=root / "tasks",
                log_path=root / "tasks.jsonl",
                poll_interval_s=0.01,
            )
            spool.start()
            spool.stop()
            self.assertEqual(len(spool.tasks), 1)
            task = spool.tasks[0]
            self.assertEqual(task["sample_rate"], 16000)
            self.assertEqual(task["channels"], 1)
            self.assertEqual(task["sample_count"], 1600)
            self.assertFalse(task["provider_called"])
            task_file = root / "tasks" / f"{task['task_id']}.json"
            self.assertTrue(task_file.exists())
            self.assertEqual(json.loads(task_file.read_text(encoding="utf-8")), task)


if __name__ == "__main__":
    unittest.main()
