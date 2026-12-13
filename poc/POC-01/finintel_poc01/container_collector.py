from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .manifest import ManifestWriter, compare_manifest_to_state
from .models import runtime_epoch, utc_now
from .state import StateStore
from .supervisor import ChannelSupervisor
from .validation import finalize_session, validate_recorded_session


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, str(default)))


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


class CollectorRuntime:
    def __init__(self) -> None:
        self.data_root = Path(os.environ.get("POC01_DATA_ROOT", "/data"))
        self.session_id = os.environ.get("POC01_SESSION_ID", "container-live-ch01")
        self.channel_id = os.environ.get("POC01_CHANNEL_ID", "ch01")
        self.source_url = os.environ.get(
            "POC01_SOURCE_URL",
            "http://source:8080/data/sources/ch01/index.m3u8",
        )
        self.spool_segment_seconds = _env_int("POC01_SPOOL_SEGMENT_SECONDS", 6)
        self.audio_fault = os.environ.get("POC01_AUDIO_FAULT", "normal")
        self.audio_fault_at_s = float(os.environ.get("POC01_AUDIO_FAULT_AT_SECONDS", "12"))
        self.audio_fault_duration_s = float(
            os.environ.get("POC01_AUDIO_FAULT_DURATION_SECONDS", "12")
        )
        self.recordings_root = self.data_root / "recordings"
        self.state_path = self.data_root / "state" / "poc01.sqlite"
        self.manifest_path = self.data_root / "manifests" / f"{self.session_id}.json"
        self.ready_path = self.data_root / "ready.json"
        self.lifecycle_path = self.data_root / "evidence" / "collector-lifecycle.jsonl"
        self.audio_root = self.data_root / "audio" / self.session_id
        self.audio_state_path = self.audio_root / "worker-state.json"
        self.stop_event = threading.Event()
        self.store = StateStore(self.state_path)
        self.store.initialize()
        self._ensure_session()
        self.supervisor = ChannelSupervisor(
            store=self.store,
            session_id=self.session_id,
            channel_id=self.channel_id,
            source_url=self.source_url,
            output_root=self.recordings_root,
            enable_audio=False,
            spool_segment_seconds=self.spool_segment_seconds,
            stall_timeout_s=15,
        )
        self.manifest_writer = ManifestWriter(
            self.store,
            self.session_id,
            self.manifest_path,
        )
        self._audio_lock = threading.Lock()
        self._audio_process: subprocess.Popen[bytes] | None = None
        self._audio_log_handle: Any = None
        self._audio_fault_result: dict[str, Any] | None = None

    def _ensure_session(self) -> None:
        try:
            self.store.get_session(self.session_id)
        except KeyError:
            self.store.create_session(
                self.session_id,
                self.channel_id,
                utc_now(),
                requested_duration_s=0,
            )

    def request_stop(self, _signum: int | None = None, _frame: object = None) -> None:
        self.store.add_event(
            "COLLECTOR_STOP_REQUESTED",
            {
                "runtime_epoch": runtime_epoch(),
                "pid": os.getpid(),
            },
            self.session_id,
        )
        self.stop_event.set()

    def run(self) -> int:
        boot_epoch = runtime_epoch()
        _append_jsonl(
            self.lifecycle_path,
            {
                "event": "starting",
                "occurred_at": utc_now(),
                "pid": os.getpid(),
                "runtime_epoch": boot_epoch,
            },
        )
        manifest_comparison = compare_manifest_to_state(
            self.store,
            self.session_id,
            self.manifest_path,
        )
        finalize_session(
            self.store,
            self.session_id,
            self.data_root / "ffprobe" / self.session_id,
        )
        self.store.add_event(
            "CONTAINER_COLLECTOR_STARTED",
            {
                "runtime_epoch": boot_epoch,
                "pid": os.getpid(),
                "manifest_comparison": manifest_comparison,
            },
            self.session_id,
        )
        self.supervisor.start()
        self.manifest_writer.start()
        self._start_audio_worker()
        if self.audio_fault != "normal":
            threading.Thread(
                target=self._audio_fault_loop,
                name="poc01-container-audio-fault",
                daemon=True,
            ).start()
        self._write_ready("running", boot_epoch)
        while not self.stop_event.wait(0.5):
            pass
        return self.stop()

    def stop(self) -> int:
        self._write_ready("stopping", runtime_epoch())
        self.supervisor.stop()
        self._stop_audio_worker()
        finalize_session(
            self.store,
            self.session_id,
            self.data_root / "ffprobe" / self.session_id,
        )
        self.manifest_writer.stop()
        self.store.add_event(
            "CONTAINER_COLLECTOR_STOPPED",
            {
                "runtime_epoch": runtime_epoch(),
                "pid": os.getpid(),
            },
            self.session_id,
        )
        if self._audio_fault_result is not None:
            result_path = self.data_root / "evidence" / "audio-fault.json"
            result_path.parent.mkdir(parents=True, exist_ok=True)
            result_path.write_text(
                json.dumps(
                    self._audio_fault_result,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        _append_jsonl(
            self.lifecycle_path,
            {
                "event": "stopped",
                "occurred_at": utc_now(),
                "pid": os.getpid(),
                "runtime_epoch": runtime_epoch(),
            },
        )
        self.ready_path.unlink(missing_ok=True)
        return 0

    def _write_ready(self, status: str, boot_epoch: str) -> None:
        payload = {
            "status": status,
            "updated_at": utc_now(),
            "pid": os.getpid(),
            "runtime_epoch": boot_epoch,
            "session_id": self.session_id,
        }
        temporary = self.ready_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.ready_path)

    def _start_audio_worker(self) -> None:
        log_path = self.audio_root / "audio-worker.stderr.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._audio_log_handle = log_path.open("ab", buffering=0)
        command = [
            sys.executable,
            "-m",
            "finintel_poc01.spool_audio",
            "--recordings-root",
            str(self.recordings_root),
            "--session-id",
            self.session_id,
            "--output-root",
            str(self.audio_root),
            "--state-path",
            str(self.audio_state_path),
            "--group-size",
            "5",
        ]
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=self._audio_log_handle,
            start_new_session=True,
        )
        with self._audio_lock:
            self._audio_process = process
        self.store.add_event(
            "SPOOL_AUDIO_WORKER_STARTED",
            {"pid": process.pid, "runtime_epoch": runtime_epoch()},
            self.session_id,
        )

    def _stop_audio_worker(self) -> None:
        with self._audio_lock:
            process = self._audio_process
            self._audio_process = None
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
        if self._audio_log_handle is not None:
            self._audio_log_handle.close()
            self._audio_log_handle = None

    def _restart_audio_worker(self) -> int:
        self._stop_audio_worker()
        self._start_audio_worker()
        with self._audio_lock:
            assert self._audio_process is not None
            return self._audio_process.pid

    def _audio_fault_loop(self) -> None:
        if self.stop_event.wait(self.audio_fault_at_s):
            return
        with self._audio_lock:
            process = self._audio_process
        if process is None or process.poll() is not None:
            return
        original_pid = process.pid
        video_before = self.supervisor.current_child("video")
        result: dict[str, Any] = {
            "mode": self.audio_fault,
            "original_pid": original_pid,
            "started_at": utc_now(),
            "duration_s": self.audio_fault_duration_s,
            "video_session_id": self.session_id,
            "upstream_http_connections": 1,
            "video_pid_before": video_before.pid if video_before is not None else None,
        }
        if self.audio_fault == "block":
            os.killpg(process.pid, signal.SIGSTOP)
            self.store.add_event(
                "SPOOL_AUDIO_WORKER_SIGSTOP",
                {"pid": original_pid, "mode": self.audio_fault},
                self.session_id,
            )
            time.sleep(self.audio_fault_duration_s)
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGCONT)
            result["new_pid"] = original_pid
        elif self.audio_fault in {"kill", "backlog"}:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            time.sleep(2 if self.audio_fault == "kill" else self.audio_fault_duration_s)
            new_pid = self._restart_audio_worker()
            result["new_pid"] = new_pid
        else:
            result["error"] = f"unknown audio fault mode: {self.audio_fault}"
        video_after = self.supervisor.current_child("video")
        result["video_pid_after"] = video_after.pid if video_after is not None else None
        result["video_alive_after_fault"] = (
            video_after is not None and video_after.process.poll() is None
        )
        result["video_pid_unchanged"] = (
            video_before is not None
            and video_after is not None
            and video_before.pid == video_after.pid
        )
        result["ended_at"] = utc_now()
        self._audio_fault_result = result

    def status(self) -> dict[str, Any]:
        session = self.store.get_session(self.session_id)
        return {
            "session": session,
            "runs": self.store.list_runs(self.session_id),
            "segments": self.store.list_segments(self.session_id),
            "gaps": self.store.list_gaps(self.session_id),
            "active_processes": self.store.active_processes(self.session_id),
            "validation": validate_recorded_session(self.store, self.session_id),
            "events": self.store.list_events(self.session_id),
            "runtime_epoch": runtime_epoch(),
        }


def _status_mode() -> int:
    data_root = Path(os.environ.get("POC01_DATA_ROOT", "/data"))
    session_id = os.environ.get("POC01_SESSION_ID", "container-live-ch01")
    store = StateStore(data_root / "state" / "poc01.sqlite")
    store.initialize()
    payload = {
        "session": store.get_session(session_id),
        "runs": store.list_runs(session_id),
        "segments": store.list_segments(session_id),
        "gaps": store.list_gaps(session_id),
        "active_processes": store.active_processes(session_id),
        "validation": validate_recorded_session(store, session_id),
        "events": store.list_events(session_id),
        "runtime_epoch": runtime_epoch(),
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


def _files_mode() -> int:
    data_root = Path(os.environ.get("POC01_DATA_ROOT", "/data"))
    session_id = os.environ.get("POC01_SESSION_ID", "container-live-ch01")
    recordings = data_root / "recordings" / session_id
    files = []
    for kind, pattern in (
        ("video_mkv", "run-*/video-*.mkv"),
        ("spool_ts", "run-*/spool/spool-*.ts"),
    ):
        for path in sorted(recordings.glob(pattern)):
            files.append(
                {
                    "kind": kind,
                    "path": str(path),
                    "size_bytes": path.stat().st_size,
                    "mtime_ns": path.stat().st_mtime_ns,
                }
            )
    tasks = []
    for path in sorted((data_root / "audio" / session_id).glob("task-*.json")):
        tasks.append(json.loads(path.read_text(encoding="utf-8")))
    print(
        json.dumps(
            {
                "session_id": session_id,
                "files": files,
                "video_mkv_count": sum(item["kind"] == "video_mkv" for item in files),
                "spool_ts_count": sum(item["kind"] == "spool_ts" for item in files),
                "audio_tasks": tasks,
                "runtime_epoch": runtime_epoch(),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FinIntel POC-01 container collector")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--files", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.status:
        return _status_mode()
    if args.files:
        return _files_mode()
    runtime = CollectorRuntime()
    signal.signal(signal.SIGTERM, runtime.request_stop)
    signal.signal(signal.SIGINT, runtime.request_stop)
    return runtime.run()


if __name__ == "__main__":
    raise SystemExit(main())
