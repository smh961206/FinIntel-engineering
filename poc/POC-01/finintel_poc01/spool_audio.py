from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import signal
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from .commands import audio_from_spool_command
from .models import utc_now


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for index, row in enumerate(csv.reader(handle)):
            if len(row) < 3:
                continue
            rows.append(
                {
                    "sequence": index,
                    "name": Path(row[0]).name,
                    "path": path.parent / Path(row[0]).name,
                    "relative_start_s": float(row[-2]),
                    "relative_end_s": float(row[-1]),
                }
            )
    return rows


class SpoolAudioWorker:
    def __init__(
        self,
        recordings_root: Path,
        session_id: str,
        output_root: Path,
        state_path: Path,
        group_size: int = 5,
        poll_interval_s: float = 0.5,
    ) -> None:
        self.recordings_root = recordings_root
        self.session_id = session_id
        self.output_root = output_root
        self.state_path = state_path
        self.group_size = group_size
        self.poll_interval_s = poll_interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="poc01-spool-audio",
            daemon=True,
        )
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=120)
        self._scan(final=True)

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval_s):
            self._scan(final=False)
            self._write_state("running")

    def _scan(self, final: bool) -> None:
        run_dirs = sorted(
            path.parent
            for path in (self.recordings_root / self.session_id).glob("run-*/spool/segments.csv")
        )
        for spool_dir in run_dirs:
            rows = _read_rows(spool_dir / "segments.csv")
            complete_rows = rows if final else rows[:-1]
            for offset in range(0, len(complete_rows) - self.group_size + 1, self.group_size):
                group = complete_rows[offset : offset + self.group_size]
                self._process_group(spool_dir.parent.name, group)
        if final:
            for spool_dir in run_dirs:
                rows = _read_rows(spool_dir / "segments.csv")
                remainder = len(rows) % self.group_size
                if remainder:
                    self._process_group(
                        spool_dir.parent.name,
                        rows[-remainder:],
                    )

    def _process_group(self, run_name: str, rows: list[dict[str, Any]]) -> None:
        if not rows or not all(Path(row["path"]).is_file() for row in rows):
            return
        first_sequence = int(rows[0]["sequence"])
        last_sequence = int(rows[-1]["sequence"])
        group_key = f"{run_name}-{first_sequence:05d}-{last_sequence:05d}"
        output_path = self.output_root / f"audio-{group_key}.wav"
        task_path = self.output_root / f"task-{group_key}.json"
        if task_path.exists() and output_path.exists():
            return
        concat_path = self.output_root / f"concat-{group_key}.txt"
        concat_path.write_text(
            "".join(f"file '{Path(row['path']).resolve()}'\n" for row in rows),
            encoding="utf-8",
        )
        temporary_output = output_path.with_name(f"{output_path.stem}.tmp.wav")
        result = subprocess.run(
            audio_from_spool_command(concat_path, temporary_output),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        (self.output_root / f"{group_key}.ffmpeg.log").write_text(
            result.stdout + result.stderr,
            encoding="utf-8",
        )
        if result.returncode != 0 or not temporary_output.exists():
            return
        try:
            with wave.open(str(temporary_output), "rb") as handle:
                sample_rate = handle.getframerate()
                channels = handle.getnchannels()
                sample_width = handle.getsampwidth()
                sample_count = handle.getnframes()
        except (wave.Error, EOFError):
            return
        if sample_rate != 16000 or channels != 1 or sample_width != 2:
            return
        os.replace(temporary_output, output_path)
        sealed_ns = max(Path(row["path"]).stat().st_mtime_ns for row in rows)
        available_ns = time.time_ns()
        task = {
            "task_id": str(uuid.uuid4()),
            "kind": "simulated_asr_task",
            "session_id": self.session_id,
            "run_name": run_name,
            "intermediate_segment_count": len(rows),
            "intermediate_segment_seconds_target": 6,
            "sequence_start": first_sequence,
            "sequence_end": last_sequence,
            "path": str(output_path),
            "sha256": sha256_file(output_path),
            "size_bytes": output_path.stat().st_size,
            "sample_rate": sample_rate,
            "channels": channels,
            "sample_count": sample_count,
            "duration_s": sample_count / sample_rate,
            "sealed_mtime_ns": sealed_ns,
            "available_ns": available_ns,
            "availability_latency_ms": (available_ns - sealed_ns) / 1_000_000,
            "available_at_utc": utc_now(),
            "provider_called": False,
            "source_paths": [str(row["path"]) for row in rows],
        }
        temporary_task = task_path.with_suffix(".json.tmp")
        temporary_task.write_text(
            json.dumps(task, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary_task, task_path)

    def _write_state(self, status: str) -> None:
        tasks = sorted(self.output_root.glob("task-*.json"))
        payload = {
            "updated_at": utc_now(),
            "status": status,
            "pid": os.getpid(),
            "task_count": len(tasks),
            "task_paths": [str(path) for path in tasks],
        }
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.state_path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-01 local spool audio worker")
    parser.add_argument("--recordings-root", required=True, type=Path)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--state-path", required=True, type=Path)
    parser.add_argument("--group-size", type=int, default=5)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    worker = SpoolAudioWorker(
        recordings_root=args.recordings_root,
        session_id=args.session_id,
        output_root=args.output_root,
        state_path=args.state_path,
        group_size=args.group_size,
    )
    stopped = threading.Event()

    def stop(_signum: int, _frame: object) -> None:
        stopped.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    worker.start()
    worker._write_state("running")
    while not stopped.wait(0.5):
        pass
    worker.stop()
    worker._write_state("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
