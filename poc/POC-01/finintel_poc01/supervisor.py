from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .commands import audio_command, spool_video_command, video_command
from .models import ProcessIdentity, iso_from_epoch, runtime_epoch
from .state import StateStore
from .validation import finalize_audio_run, finalize_video_run


@dataclass
class ManagedChild:
    process: subprocess.Popen[bytes]
    identity: ProcessIdentity
    process_id: str
    progress_path: Path
    log_handle: BinaryIO

    @property
    def pid(self) -> int:
        return self.process.pid


def process_matches(pid: int, marker: str) -> bool:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "pgid=,command="],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 1:
        return False
    if result.returncode != 0:
        raise RuntimeError(
            f"unable to verify process identity for pid={pid}: {result.stderr.strip()}"
        )
    command = result.stdout.strip()
    return marker in command and "ffmpeg" in command


def process_group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_group(
    pid: int,
    pgid: int,
    marker: str,
    process: subprocess.Popen[bytes] | None = None,
) -> int | None:
    if not process_matches(pid, marker):
        return process.poll() if process is not None else None
    for requested_signal, timeout_s in (
        (signal.SIGINT, 5.0),
        (signal.SIGTERM, 2.0),
        (signal.SIGKILL, 2.0),
    ):
        try:
            os.killpg(pgid, requested_signal)
        except ProcessLookupError:
            break
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if process is not None:
                if process.poll() is not None:
                    return process.returncode
            elif not process_group_alive(pgid):
                return None
            time.sleep(0.1)
    if process is not None:
        return process.poll()
    return None


class ChannelSupervisor:
    def __init__(
        self,
        store: StateStore,
        session_id: str,
        channel_id: str,
        source_url: str,
        output_root: Path,
        *,
        enable_audio: bool = True,
        spool_segment_seconds: int | None = None,
        stall_timeout_s: float = 12.0,
        restart_delay_s: float = 2.0,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self.channel_id = channel_id
        self.source_url = source_url
        self.output_root = output_root
        self.enable_audio = enable_audio
        self.spool_segment_seconds = spool_segment_seconds
        self.stall_timeout_s = stall_timeout_s
        self.restart_delay_s = restart_delay_s
        self.stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._current_run_id: str | None = None
        self._children: dict[str, ManagedChild | None] = {"video": None, "audio": None}
        self._lock = threading.Lock()

    def start(self) -> None:
        self._recover_orphans()
        video_thread = threading.Thread(
            target=self._video_loop,
            name=f"poc01-video-{self.channel_id}",
            daemon=True,
        )
        self._threads.append(video_thread)
        video_thread.start()
        if self.enable_audio:
            audio_thread = threading.Thread(
                target=self._audio_loop,
                name=f"poc01-audio-{self.channel_id}",
                daemon=True,
            )
            self._threads.append(audio_thread)
            audio_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        for thread in self._threads:
            thread.join(timeout=20)

    def current_child(self, kind: str) -> ManagedChild | None:
        with self._lock:
            return self._children.get(kind)

    def wait_until_active(self, kind: str, timeout_s: float) -> ManagedChild:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            child = self.current_child(kind)
            if child is not None and child.process.poll() is None:
                return child
            time.sleep(0.1)
        raise TimeoutError(f"{kind} child did not become active for {self.channel_id}")

    def _recover_orphans(self) -> None:
        active = self.store.active_processes(self.session_id)
        affected_runs: dict[str, str] = {}
        current_epoch = runtime_epoch()
        for process_row in active:
            pid = int(process_row["pid"])
            pgid = int(process_row["pgid"])
            marker = str(process_row["marker"])
            recorded_epoch = str(process_row.get("runtime_epoch") or "host")
            same_namespace = recorded_epoch in {"host", current_epoch}
            matched = same_namespace and process_matches(pid, marker)
            status = "STALE_FOREIGN_NAMESPACE"
            if same_namespace:
                status = "STALE_NOT_FOUND"
            if matched:
                terminate_group(pid, pgid, marker)
                status = "ORPHAN_TERMINATED"
            self.store.finish_process(str(process_row["id"]), status)
            run_reason = "STALE_RUN_NOT_FOUND"
            if matched:
                run_reason = "ORPHAN_RECOVERED"
            elif not same_namespace:
                run_reason = "CONTAINER_ABRUPT_RESTART"
            affected_runs[str(process_row["run_id"])] = run_reason
            self.store.add_event(
                "SUPERVISOR_ORPHAN_RECOVERY",
                {
                    "pid": pid,
                    "pgid": pgid,
                    "kind": process_row["kind"],
                    "recorded_runtime_epoch": recorded_epoch,
                    "current_runtime_epoch": current_epoch,
                    "same_namespace": same_namespace,
                    "matched": matched,
                    "status": status,
                },
                str(process_row["session_id"]),
                str(process_row["run_id"]),
            )
        for run_id, run_reason in affected_runs.items():
            self.store.finish_run(
                run_id,
                status="INTERRUPTED",
                reason=run_reason,
                exit_code=None,
            )
            run = next(
                (item for item in self.store.list_runs(self.session_id) if item["id"] == run_id),
                None,
            )
            if run is not None:
                finalize_video_run(
                    self.store,
                    self.session_id,
                    run,
                    self.output_root / self.session_id / "ffprobe",
                )

    def _video_loop(self) -> None:
        while not self.stop_event.is_set():
            run_dir = self.output_root / self.session_id / f"run-{uuid.uuid4().hex[:8]}"
            run = self.store.create_run(self.session_id, run_dir)
            run_id = str(run["id"])
            with self._lock:
                self._current_run_id = run_id
            self.store.set_run_status(run_id, "RECORDING")
            self.store.add_event(
                "RECORDING_RUN_STARTED",
                {
                    "run_index": run["run_index"],
                    "channel_id": self.channel_id,
                    "output_dir": run["output_dir"],
                },
                self.session_id,
                run_id,
            )
            progress_path = run_dir / "video.progress"
            command = video_command(
                self.source_url,
                run_dir,
                progress_path,
            )
            if self.spool_segment_seconds is not None:
                spool_dir = run_dir / "spool"
                spool_dir.mkdir(parents=True, exist_ok=True)
                command = spool_video_command(
                    self.source_url,
                    run_dir,
                    progress_path,
                    spool_dir,
                    self.spool_segment_seconds,
                )
            child = self._spawn(
                run_id,
                "video",
                command,
                progress_path,
            )
            with self._lock:
                self._children["video"] = child
            reason = self._monitor(child, run_id, "video")
            exit_code = child.process.poll()
            child.log_handle.close()
            clean_stop = self.stop_event.is_set() and reason == "REQUESTED_STOP"
            final_status = "STOPPED" if clean_stop else "INTERRUPTED"
            self.store.finish_process(
                child.process_id,
                "STOPPED" if clean_stop else "EXITED",
            )
            self.store.finish_run(run_id, final_status, reason, exit_code)
            self.store.add_event(
                "RECORDING_RUN_ENDED",
                {
                    "run_index": run["run_index"],
                    "reason": reason,
                    "exit_code": exit_code,
                    "started_at": run["started_at"],
                    "ended_at_epoch": time.time(),
                },
                self.session_id,
                run_id,
            )
            finalize_video_run(
                self.store,
                self.session_id,
                {
                    **run,
                    "status": final_status,
                    "reason": reason,
                },
                self.output_root / self.session_id / "ffprobe",
            )
            with self._lock:
                if self._children["video"] is child:
                    self._children["video"] = None
            if self.stop_event.wait(self.restart_delay_s):
                break

    def _audio_loop(self) -> None:
        while not self.stop_event.is_set():
            with self._lock:
                run_id = self._current_run_id
            if run_id is None:
                if self.stop_event.wait(0.2):
                    break
                continue
            runs = self.store.list_runs(self.session_id)
            run = next((item for item in runs if item["id"] == run_id), None)
            if run is None:
                if self.stop_event.wait(0.2):
                    break
                continue
            run_dir = Path(str(run["output_dir"]))
            run_dir.mkdir(parents=True, exist_ok=True)
            progress_path = run_dir / f"audio-{uuid.uuid4().hex[:6]}.progress"
            child = self._spawn(
                run_id,
                "audio",
                audio_command(self.source_url, run_dir, progress_path),
                progress_path,
            )
            with self._lock:
                self._children["audio"] = child
            reason = self._monitor(child, run_id, "audio")
            exit_code = child.process.poll()
            child.log_handle.close()
            self.store.finish_process(
                child.process_id,
                "STOPPED" if self.stop_event.is_set() else "EXITED",
            )
            self.store.add_event(
                "AUDIO_SIDECAR_ENDED",
                {
                    "reason": reason,
                    "exit_code": exit_code,
                    "pid": child.pid,
                },
                self.session_id,
                run_id,
            )
            finalize_audio_run(
                self.store,
                self.session_id,
                run,
                self.output_root / self.session_id / "ffprobe",
                float(run["media_start_pts"]) if run["media_start_pts"] is not None else None,
            )
            with self._lock:
                if self._children["audio"] is child:
                    self._children["audio"] = None
            if self.stop_event.wait(self.restart_delay_s):
                break

    def _spawn(
        self,
        run_id: str,
        kind: str,
        command: list[str],
        progress_path: Path,
    ) -> ManagedChild:
        log_path = progress_path.with_suffix(".stderr.log")
        log_handle = log_path.open("ab", buffering=0)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_handle,
            start_new_session=True,
        )
        marker = str(progress_path.parent)
        identity = ProcessIdentity(
            pid=process.pid,
            pgid=process.pid,
            started_epoch=time.time(),
            marker=marker,
            runtime_epoch=runtime_epoch(),
        )
        process_id = self.store.add_process(run_id, kind, identity)
        self.store.add_event(
            f"{kind.upper()}_PROCESS_STARTED",
            {
                **identity.as_dict(),
                "started_at": iso_from_epoch(identity.started_epoch),
                "kind": kind,
            },
            self.session_id,
            run_id,
        )
        return ManagedChild(
            process=process,
            identity=identity,
            process_id=process_id,
            progress_path=progress_path,
            log_handle=log_handle,
        )

    def _monitor(self, child: ManagedChild, run_id: str, kind: str) -> str:
        while child.process.poll() is None:
            if self.stop_event.is_set():
                terminate_group(
                    child.pid,
                    child.identity.pgid,
                    child.identity.marker,
                    child.process,
                )
                return "REQUESTED_STOP"
            progress_time = (
                child.progress_path.stat().st_mtime
                if child.progress_path.exists()
                else child.identity.started_epoch
            )
            if time.time() - progress_time > self.stall_timeout_s:
                self.store.add_event(
                    "PROCESS_WATCHDOG_STALL",
                    {
                        "pid": child.pid,
                        "kind": kind,
                        "progress_age_s": time.time() - progress_time,
                    },
                    self.session_id,
                    run_id,
                )
                terminate_group(
                    child.pid,
                    child.identity.pgid,
                    child.identity.marker,
                    child.process,
                )
                return "WATCHDOG_STALL"
            time.sleep(0.25)
        exit_code = child.process.returncode
        return "EXIT_ZERO" if exit_code == 0 else f"EXIT_{exit_code}"


def wait_for_session_media(
    store: StateStore,
    session_id: str,
    minimum_video_segments: int,
    timeout_s: float,
) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        video_count = len(
            [
                segment
                for segment in store.list_segments(session_id, "video")
                if Path(str(segment["path"])).exists()
            ]
        )
        if video_count >= minimum_video_segments:
            return True
        time.sleep(0.5)
    return False


def active_ffmpeg_children(store: StateStore, session_id: str) -> list[dict[str, Any]]:
    return store.active_processes(session_id)
