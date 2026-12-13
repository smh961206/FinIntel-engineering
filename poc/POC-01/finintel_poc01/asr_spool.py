from __future__ import annotations

import json
import os
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from .models import utc_now
from .validation import sha256_file


class AudioTaskSpool:
    """Turns stable, validated WAV files into synthetic ASR task descriptors."""

    def __init__(
        self,
        watch_dir: Path,
        spool_dir: Path,
        log_path: Path,
        poll_interval_s: float = 0.2,
    ) -> None:
        self.watch_dir = watch_dir
        self.spool_dir = spool_dir
        self.log_path = log_path
        self.poll_interval_s = poll_interval_s
        self._known_sizes: dict[Path, int] = {}
        self._ready: set[Path] = set()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="poc01-audio-task-spool",
            daemon=True,
        )
        self.tasks: list[dict[str, Any]] = []
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        self.log_path.write_text("", encoding="utf-8")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        self._scan(final=True)

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval_s):
            self._scan(final=False)

    def _scan(self, final: bool) -> None:
        for path in sorted(self.watch_dir.glob("audio-*.wav")):
            if path in self._ready:
                continue
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            previous = self._known_sizes.get(path)
            self._known_sizes[path] = size
            if previous != size and not final:
                continue
            try:
                with wave.open(str(path), "rb") as handle:
                    sample_rate = handle.getframerate()
                    channels = handle.getnchannels()
                    sample_width = handle.getsampwidth()
                    sample_count = handle.getnframes()
            except (wave.Error, EOFError):
                continue
            duration_s = sample_count / sample_rate if sample_rate else 0.0
            if not (
                sample_rate == 16000
                and channels == 1
                and sample_width == 2
                and 0.01 < duration_s <= 31.0
            ):
                continue
            sealed_ns = path.stat().st_mtime_ns
            available_ns = time.time_ns()
            task = {
                "task_id": str(uuid.uuid4()),
                "kind": "simulated_asr_task",
                "path": str(path),
                "sha256": sha256_file(path),
                "size_bytes": size,
                "sample_rate": sample_rate,
                "channels": channels,
                "sample_count": sample_count,
                "duration_s": duration_s,
                "sealed_at_utc": utc_now(),
                "available_at_utc": utc_now(),
                "sealed_mtime_ns": sealed_ns,
                "available_ns": available_ns,
                "availability_latency_ms": (available_ns - sealed_ns) / 1_000_000,
                "provider_called": False,
            }
            task_path = self.spool_dir / f"{task['task_id']}.json"
            temporary_path = task_path.with_suffix(".json.tmp")
            temporary_path.write_text(
                json.dumps(task, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary_path, task_path)
            self.tasks.append(task)
            self._ready.add(path)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(task, ensure_ascii=False, sort_keys=True) + "\n")
