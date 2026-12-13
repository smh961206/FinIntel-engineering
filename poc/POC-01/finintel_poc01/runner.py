from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .asr_spool import AudioTaskSpool
from .commands import (
    audio_raw_block_command,
    ffprobe_json_command,
    multi_output_block_command,
    recover_mkv_command,
)
from .http_source import SourceHTTPServer, start_http_server
from .metrics import ResourceSampler
from .models import iso_from_epoch, utc_now
from .playback import (
    build_playback_sample,
    raw_range_check,
    run_chromium_check,
    write_browser_page,
)
from .source_farm import (
    BlockedPipeSink,
    SourceFarm,
    blocked_pipe_note,
)
from .state import StateStore
from .supervisor import (
    ChannelSupervisor,
    active_ffmpeg_children,
    process_group_alive,
    process_matches,
    terminate_group,
)
from .validation import (
    probe_media,
    run_capture,
    validate_recorded_session,
)

MAIN_RECORDING_SECONDS = 145.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run FinIntel POC-01 synthetic media POC")
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Directory for generated evidence and raw media",
    )
    parser.add_argument(
        "--main-duration",
        type=float,
        default=MAIN_RECORDING_SECONDS,
        help="Concurrent recording duration in seconds",
    )
    parser.add_argument(
        "--external-browser",
        action="store_true",
        help="Pause the final playback phase until a separately launched Chrome loads the page",
    )
    return parser.parse_args()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def command_output(argv: list[str]) -> dict[str, Any]:
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "command": argv,
        "exit_code": result.returncode,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


def _sysctl(name: str) -> int | None:
    result = subprocess.run(
        ["sysctl", "-n", name],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        return int(result.stdout.strip())
    except ValueError:
        return None


def capture_environment(output: Path) -> dict[str, Any]:
    memory_bytes = _sysctl("hw.memsize")
    payload = {
        "captured_at": utc_now(),
        "timezone": "Asia/Shanghai",
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "memory_bytes": memory_bytes,
            "workspace_free_bytes": shutil.disk_usage(output).free,
        },
        "git": command_output(["git", "rev-parse", "HEAD"]),
        "git_status": command_output(["git", "status", "--short"]),
        "ffmpeg": command_output(["ffmpeg", "-version"]),
        "ffprobe": command_output(["ffprobe", "-version"]),
        "chrome": command_output(
            ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--version"]
        ),
        "authorization": {
            "synthetic_media_only": True,
            "loopback_only": True,
            "real_platform_calls": False,
            "paid_api_calls": False,
            "real_asr_calls": False,
            "tls_verification_disabled": False,
        },
    }
    write_json(output / "evidence" / "environment.json", payload)
    return payload


def _spawn_blocked_postprocessor(marker: Path) -> subprocess.Popen[bytes]:
    script = (
        "import os, signal, time; "
        "open(os.environ['POC01_MARKER'], 'w', encoding='utf-8').write('blocked'); "
        "os.kill(os.getpid(), signal.SIGSTOP); "
        "time.sleep(0.1)"
    )
    environment = os.environ.copy()
    environment["POC01_MARKER"] = str(marker)
    return subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        start_new_session=True,
    )


def _process_state(pid: int) -> str:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "state="],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def run_concurrent_capture(
    *,
    store: StateStore,
    farm: SourceFarm,
    output: Path,
    duration_s: float,
) -> dict[str, Any]:
    sessions: dict[str, str] = {}
    supervisors: list[ChannelSupervisor] = []
    blocked_marker = output / "data" / "faults" / "postprocessor-blocked.marker"
    blocked_marker.parent.mkdir(parents=True, exist_ok=True)
    for spec in farm.specs():
        session_id = f"live-{spec.channel_id}-{uuid.uuid4().hex[:10]}"
        sessions[spec.channel_id] = session_id
        store.create_session(
            session_id=session_id,
            channel_id=spec.channel_id,
            capture_started_at=utc_now(),
            requested_duration_s=duration_s,
        )
        supervisors.append(
            ChannelSupervisor(
                store=store,
                session_id=session_id,
                channel_id=spec.channel_id,
                source_url=farm.url(spec.channel_id),
                output_root=output / "data" / "recordings",
                enable_audio=True,
            )
        )

    sampler = ResourceSampler(
        data_root=output / "data",
        http_state=farm_server_state(farm),
        output_path=output / "raw" / "resource-samples.jsonl",
        interval_s=2.0,
    )
    sampler.start()
    started_epoch = time.time()
    for supervisor in supervisors:
        supervisor.start()
    blocked_process = _spawn_blocked_postprocessor(blocked_marker)
    time.sleep(0.8)
    blocked_state = _process_state(blocked_process.pid)
    store.add_event(
        "POSTPROCESSOR_BLOCKED",
        {
            "pid": blocked_process.pid,
            "process_state": blocked_state,
            "marker_exists": blocked_marker.exists(),
        },
        sessions["ch01"],
    )
    time.sleep(14.0)
    blocked_duration = time.time() - started_epoch
    if blocked_process.poll() is None:
        blocked_process.send_signal(signal.SIGCONT)
    blocked_process.wait(timeout=5)
    store.add_event(
        "POSTPROCESSOR_RESUMED",
        {
            "pid": blocked_process.pid,
            "suspended_observation_s": blocked_duration,
            "exit_code": blocked_process.returncode,
        },
        sessions["ch01"],
    )
    time.sleep(max(0.0, duration_s - (time.time() - started_epoch)))
    for supervisor in supervisors:
        supervisor.stop()
    sampler.stop()
    ended_epoch = time.time()

    for _channel_id, session_id in sessions.items():
        run_finalize(session_id, store, output)
    validations = {
        channel_id: validate_recorded_session(store, session_id)
        for channel_id, session_id in sessions.items()
    }
    summary = {
        "started_at": iso_from_epoch(started_epoch),
        "ended_at": iso_from_epoch(ended_epoch),
        "wall_duration_s": ended_epoch - started_epoch,
        "channels": list(sessions),
        "sessions": sessions,
        "postprocessor_block": {
            "pid": blocked_process.pid,
            "state_during_block": blocked_state,
            "marker_exists": blocked_marker.exists(),
            "observed_s": blocked_duration,
            "resumed_exit_code": blocked_process.returncode,
        },
        "resource_summary": sampler.summary(),
        "session_validation": validations,
        "recording_during_block_ok": all(
            item["video_segment_count"] >= 2 and item["video_integrity_ok"]
            for item in validations.values()
        ),
    }
    write_json(output / "raw" / "concurrent-capture.json", summary)
    return summary


_FARM_SERVER_STATE: Any = None


def farm_server_state(farm: SourceFarm) -> Any:
    if _FARM_SERVER_STATE is None:
        raise RuntimeError("HTTP source state is not initialized")
    return _FARM_SERVER_STATE


def _wait_video_child(
    supervisor: ChannelSupervisor,
    timeout_s: float,
) -> Any:
    return supervisor.wait_until_active("video", timeout_s)


def _video_bytes(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.glob("multi-video-*.mkv"))


def run_multi_output_block_test(farm: SourceFarm, output: Path) -> dict[str, Any]:
    run_dir = output / "data" / "faults" / f"multi-output-block-{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(parents=True, exist_ok=True)
    sink = BlockedPipeSink(run_dir / "blocked-audio.fifo")
    log_path = run_dir / "ffmpeg.stderr.log"
    log_handle = log_path.open("ab", buffering=0)
    process = subprocess.Popen(
        multi_output_block_command(farm.url("ch01"), run_dir, sink.output_url),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        start_new_session=True,
    )
    started = time.monotonic()
    samples: list[dict[str, Any]] = []
    last_growth = 0.0
    previous = -1
    try:
        while time.monotonic() - started < 12:
            elapsed = time.monotonic() - started
            size = _video_bytes(run_dir)
            if size > previous:
                last_growth = elapsed
                previous = size
            samples.append(
                {
                    "elapsed_s": elapsed,
                    "ffmpeg_alive": process.poll() is None,
                    "video_bytes": size,
                }
            )
            time.sleep(0.5)
    finally:
        if process.poll() is None:
            terminate_group(process.pid, process.pid, str(run_dir), process)
        log_handle.close()
        sink.close()
    durations: list[float] = []
    for path in sorted(run_dir.glob("multi-video-*.mkv")):
        probe_result = run_capture(ffprobe_json_command(path))
        if probe_result.returncode == 0:
            payload = json.loads(probe_result.stdout)
            value = payload.get("format", {}).get("duration")
            if value is not None:
                durations.append(float(value))
    payload_result: dict[str, Any] = {
        "sink": blocked_pipe_note(sink),
        "ffmpeg_exit_code": process.returncode,
        "ffmpeg_was_alive_at_end": process.returncode is None,
        "video_growth_until_s": last_growth,
        "video_segment_count": len(durations),
        "video_media_duration_s": sum(durations),
        "isolation_passed": last_growth >= 10.0,
        "samples": samples,
        "stderr_path": str(log_path),
    }
    write_json(output / "raw" / "multi-output-block.json", payload_result)
    return payload_result


def run_independent_audio_block_test(
    farm: SourceFarm,
    store: StateStore,
    output: Path,
) -> dict[str, Any]:
    session_id = f"fault-audio-block-{uuid.uuid4().hex[:10]}"
    store.create_session(session_id, "ch02", utc_now(), 15.0)
    supervisor = ChannelSupervisor(
        store=store,
        session_id=session_id,
        channel_id="ch02",
        source_url=farm.url("ch02"),
        output_root=output / "data" / "recordings",
        enable_audio=False,
    )
    sink = BlockedPipeSink(output / "data" / "faults" / f"audio-block-{uuid.uuid4().hex[:8]}.fifo")
    log_path = output / "data" / "faults" / "audio-block.stderr.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("ab", buffering=0)
    audio_process = subprocess.Popen(
        audio_raw_block_command(farm.url("ch02"), sink.output_url),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        start_new_session=True,
    )
    supervisor.start()
    video_child = _wait_video_child(supervisor, 10)
    initial_pid = video_child.pid
    time.sleep(14)
    video_alive_after = video_child.process.poll() is None
    audio_alive_during = audio_process.poll() is None
    supervisor.stop()
    if audio_process.poll() is None:
        terminate_group(
            audio_process.pid,
            audio_process.pid,
            farm.url("ch02"),
            audio_process,
        )
    log_handle.close()
    sink.close()
    run_finalize(session_id, store, output)
    validation = validate_recorded_session(store, session_id)
    runs = store.list_runs(session_id)
    result = {
        "session_id": session_id,
        "video_pid": initial_pid,
        "video_alive_after_block_s": video_alive_after,
        "audio_writer_alive_during_block": audio_alive_during,
        "audio_sink": blocked_pipe_note(sink),
        "video_runs": runs,
        "validation": validation,
        "isolation_passed": (
            video_alive_after
            and audio_alive_during
            and validation["video_segment_count"] >= 1
            and sum(validation["video_durations_s"]) >= 13.0
        ),
    }
    write_json(output / "raw" / "independent-audio-block.json", result)
    return result


def run_child_kill_and_file_recovery_test(
    farm: SourceFarm,
    store: StateStore,
    output: Path,
) -> dict[str, Any]:
    session_id = f"fault-child-kill-{uuid.uuid4().hex[:10]}"
    store.create_session(session_id, "ch03", utc_now(), 24.0)
    supervisor = ChannelSupervisor(
        store=store,
        session_id=session_id,
        channel_id="ch03",
        source_url=farm.url("ch03"),
        output_root=output / "data" / "recordings",
        enable_audio=False,
        stall_timeout_s=12,
    )
    supervisor.start()
    first_child = _wait_video_child(supervisor, 10)
    time.sleep(7)
    killed_pid = first_child.pid
    os.killpg(first_child.identity.pgid, signal.SIGKILL)
    time.sleep(14)
    supervisor.stop()
    run_finalize(session_id, store, output)
    runs = store.list_runs(session_id)
    recovered_events = [
        event
        for event in store.list_events(session_id)
        if event["kind"] in {"PARTIAL_MKV_RECOVERED", "PARTIAL_MKV_RECOVERY_FAILED"}
    ]
    validation = validate_recorded_session(store, session_id)
    result = {
        "session_id": session_id,
        "killed_pid": killed_pid,
        "run_count": len(runs),
        "runs": runs,
        "recovery_events": recovered_events,
        "validation": validation,
        "restart_passed": len(runs) >= 2 and not process_group_alive(first_child.identity.pgid),
    }
    write_json(output / "raw" / "child-kill.json", result)
    return result


def run_network_outage_test(
    farm: SourceFarm,
    store: StateStore,
    server: SourceHTTPServer,
    output: Path,
) -> dict[str, Any]:
    session_id = f"fault-network-{uuid.uuid4().hex[:10]}"
    store.create_session(session_id, "ch04", utc_now(), 45.0)
    supervisor = ChannelSupervisor(
        store=store,
        session_id=session_id,
        channel_id="ch04",
        source_url=farm.url("ch04"),
        output_root=output / "data" / "recordings",
        enable_audio=False,
        stall_timeout_s=10,
    )
    supervisor.start()
    _wait_video_child(supervisor, 10)
    time.sleep(7)
    outage_started = time.time()
    server.state.set_network_down(True)
    store.add_event("SIMULATED_NETWORK_OUTAGE_STARTED", {}, session_id)
    time.sleep(14)
    server.state.set_network_down(False)
    outage_ended = time.time()
    store.add_event(
        "SIMULATED_NETWORK_OUTAGE_ENDED",
        {"observed_duration_s": outage_ended - outage_started},
        session_id,
    )
    time.sleep(18)
    supervisor.stop()
    run_finalize(session_id, store, output)
    runs = store.list_runs(session_id)
    gaps = store.list_gaps(session_id)
    validation = validate_recorded_session(store, session_id)
    result = {
        "session_id": session_id,
        "outage_started_at": iso_from_epoch(outage_started),
        "outage_ended_at": iso_from_epoch(outage_ended),
        "outage_duration_s": outage_ended - outage_started,
        "run_count": len(runs),
        "runs": runs,
        "gaps": gaps,
        "validation": validation,
        "gap_mapping_passed": bool(gaps),
    }
    write_json(output / "raw" / "network-outage.json", result)
    return result


def _wait_active_process(
    store: StateStore,
    session_id: str,
    timeout_s: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        active = active_ffmpeg_children(store, session_id)
        if active:
            return active[0]
        time.sleep(0.2)
    raise TimeoutError("worker did not register an active ffmpeg child")


def run_supervisor_orphan_test(
    farm: SourceFarm,
    store: StateStore,
    output: Path,
) -> dict[str, Any]:
    session_id = f"fault-supervisor-kill-{uuid.uuid4().hex[:10]}"
    store.create_session(session_id, "ch05", utc_now(), 35.0)
    worker_stderr = output / "raw" / "worker-stderr.log"
    worker_stderr.parent.mkdir(parents=True, exist_ok=True)
    log_handle = worker_stderr.open("ab", buffering=0)
    worker_command = [
        sys.executable,
        "-m",
        "finintel_poc01.worker",
        "--db",
        str(store.path),
        "--session-id",
        session_id,
        "--channel-id",
        "ch05",
        "--source-url",
        farm.url("ch05"),
        "--output-root",
        str(output / "data" / "recordings"),
        "--disable-audio",
    ]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    first_worker = subprocess.Popen(
        worker_command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        env=environment,
        start_new_session=True,
    )
    first_child = _wait_active_process(store, session_id, 12)
    time.sleep(6)
    os.kill(first_worker.pid, signal.SIGKILL)
    first_worker.wait(timeout=5)
    time.sleep(2)
    orphan_alive = process_matches(int(first_child["pid"]), str(first_child["marker"]))
    second_worker = subprocess.Popen(
        worker_command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        env=environment,
        start_new_session=True,
    )
    time.sleep(15)
    second_worker.send_signal(signal.SIGTERM)
    try:
        second_worker.wait(timeout=60)
    except subprocess.TimeoutExpired:
        terminate_group(
            second_worker.pid,
            second_worker.pid,
            str(store.path),
            second_worker,
        )
    log_handle.close()
    run_finalize(session_id, store, output)
    runs = store.list_runs(session_id)
    active_after = store.active_processes(session_id)
    old_alive_after = process_matches(int(first_child["pid"]), str(first_child["marker"]))
    result = {
        "session_id": session_id,
        "first_worker_pid": first_worker.pid,
        "first_child": first_child,
        "orphan_alive_after_supervisor_kill": orphan_alive,
        "old_child_alive_after_recovery": old_alive_after,
        "run_count": len(runs),
        "runs": runs,
        "active_processes_after_stop": active_after,
        "orphan_recovery_passed": (
            orphan_alive and not old_alive_after and len(runs) >= 2 and not active_after
        ),
    }
    write_json(output / "raw" / "supervisor-orphan.json", result)
    return result


def run_controlled_truncation_recovery(
    source_path: Path,
    output: Path,
) -> dict[str, Any]:
    fault_dir = output / "data" / "faults" / "truncated-recovery"
    fault_dir.mkdir(parents=True, exist_ok=True)
    truncated = fault_dir / "truncated.mkv"
    recovered = fault_dir / "recovered.mkv"
    shutil.copyfile(source_path, truncated)
    with truncated.open("r+b") as handle:
        original_size = truncated.stat().st_size
        handle.truncate(max(1, int(original_size * 0.82)))
    pre_probe, pre_status = probe_media(truncated, fault_dir / "truncated.ffprobe.json")
    recovery_result = run_capture(recover_mkv_command(truncated, recovered), timeout=120)
    post_probe = None
    post_status = "NOT_CREATED"
    if recovered.exists():
        post_probe, post_status = probe_media(
            recovered,
            fault_dir / "recovered.ffprobe.json",
        )
    result = {
        "source_path": str(source_path),
        "truncated_path": str(truncated),
        "truncated_size_bytes": truncated.stat().st_size,
        "original_size_bytes": original_size,
        "pre_probe_status": pre_status,
        "pre_probe": pre_probe,
        "recovery_exit_code": recovery_result.returncode,
        "recovery_stderr": recovery_result.stderr,
        "recovered_path": str(recovered),
        "recovered_size_bytes": recovered.stat().st_size if recovered.exists() else 0,
        "post_probe_status": post_status,
        "post_probe": post_probe,
        "recovery_passed": (
            recovery_result.returncode == 0
            and post_probe is not None
            and float(post_probe.get("format", {}).get("duration", 0)) > 0
        ),
    }
    write_json(output / "raw" / "truncated-recovery.json", result)
    return result


def run_simulated_asr_availability_test(
    farm: SourceFarm,
    output: Path,
) -> dict[str, Any]:
    run_dir = output / "data" / "faults" / f"asr-availability-{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(parents=True, exist_ok=True)
    spool = AudioTaskSpool(
        watch_dir=run_dir,
        spool_dir=run_dir / "task-spool",
        log_path=run_dir / "asr-tasks.jsonl",
    )
    progress_path = run_dir / "audio.progress"
    log_path = run_dir / "audio.stderr.log"
    log_handle = log_path.open("ab", buffering=0)
    spool.start()
    process = subprocess.Popen(
        audio_raw_segment_command(farm.url("ch01"), run_dir, progress_path),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        start_new_session=True,
    )
    time.sleep(36)
    terminate_group(process.pid, process.pid, str(run_dir), process)
    log_handle.close()
    spool.stop()
    latencies = [float(task["availability_latency_ms"]) for task in spool.tasks]
    result = {
        "run_dir": str(run_dir),
        "ffmpeg_exit_code": process.returncode,
        "provider_called": False,
        "task_count": len(spool.tasks),
        "tasks": spool.tasks,
        "availability_latency_ms": {
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
            "values": latencies,
        },
        "tail_task_present": any(float(task["duration_s"]) < 30 for task in spool.tasks),
        "passed": (
            len(spool.tasks) >= 2
            and all(float(task["duration_s"]) <= 31 for task in spool.tasks)
            and any(float(task["duration_s"]) < 30 for task in spool.tasks)
        ),
    }
    write_json(output / "raw" / "simulated-asr-availability.json", result)
    return result


def audio_raw_segment_command(
    source_url: str,
    output_dir: Path,
    progress_path: Path,
) -> list[str]:
    from .commands import _http_input

    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        "-progress",
        str(progress_path),
        "-stats_period",
        "1",
        *_http_input(source_url),
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        "aresample=16000",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-copyts",
        "-f",
        "segment",
        "-segment_time",
        "30",
        "-segment_time_delta",
        "0.05",
        "-segment_format",
        "wav",
        "-segment_list",
        str(output_dir / "audio.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "+live",
        "-reset_timestamps",
        "0",
        str(output_dir / "audio-%05d.wav"),
    ]


def run_finalize(session_id: str, store: StateStore, output: Path) -> None:
    from .validation import finalize_session

    finalize_session(
        store,
        session_id,
        output / "raw" / "ffprobe" / session_id,
    )


def select_playback_segments(
    store: StateStore,
    session_id: str,
) -> list[Path]:
    segments = store.list_segments(session_id, "video")
    verified = [
        Path(str(segment["path"])) for segment in segments if segment["status"] == "VERIFIED"
    ]
    return verified[:2]


def wait_for_external_browser(
    server: SourceHTTPServer,
    output: Path,
    page_url: str,
    timeout_s: float = 90,
) -> dict[str, Any]:
    evidence_dir = output / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = evidence_dir / "chromium-seek.png"
    screenshot_path.unlink(missing_ok=True)
    profile_path = output / "data" / f"browser-profile-external-{uuid.uuid4().hex[:8]}"
    request = {
        "page_url": page_url,
        "screenshot_path": str(screenshot_path),
        "profile_path": str(profile_path),
        "ready_file": str(output / "raw" / "browser-request.json"),
    }
    request_path = Path(request["ready_file"])
    write_json(request_path, request)
    deadline = time.monotonic() + timeout_s
    results: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        results = server.state.browser_results_snapshot()
        if any(result.get("status") in {"ready", "error"} for result in results):
            break
        time.sleep(0.5)
    results = server.state.browser_results_snapshot()
    ready = any(result.get("status") == "ready" for result in results)
    results_path = evidence_dir / "chromium-results.json"
    write_json(results_path, results)
    screenshot_deadline = time.monotonic() + 10
    while not screenshot_path.exists() and time.monotonic() < screenshot_deadline:
        time.sleep(0.25)
    return {
        "chrome_path": str(playback_chrome_path()),
        "launcher_command": "external_Chrome_launched_by_reproduction_script",
        "launcher_exit_code": 0 if ready else 1,
        "ready": ready,
        "results": results,
        "results_path": str(results_path),
        "screenshot_path": str(screenshot_path),
        "screenshot_exists": screenshot_path.exists(),
        "stdout_tail": "",
        "stderr_tail": "" if ready else "external browser beacon timeout",
    }


def playback_chrome_path() -> Path:
    return Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def write_database_exports(store: StateStore, output: Path) -> None:
    snapshot = store.snapshot()
    write_json(output / "raw" / "state-snapshot.json", snapshot)
    events: list[dict[str, Any]] = []
    for session in snapshot["sessions"]:
        events.extend(store.list_events(str(session["id"])))
    write_json(output / "raw" / "events.json", events)
    with (output / "raw" / "events.jsonl").open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def write_http_requests(server: SourceHTTPServer, output: Path) -> None:
    records = server.state.records_snapshot()
    write_json(output / "raw" / "http-requests.json", records)
    request_path = output / "raw" / "http-requests.csv"
    with request_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["occurred_at", "method", "path", "status", "range", "body_bytes"],
        )
        writer.writeheader()
        writer.writerows(records)


def determine_conclusions(
    concurrent: dict[str, Any],
    multi_output: dict[str, Any],
    audio_block: dict[str, Any],
    child_kill: dict[str, Any],
    network: dict[str, Any],
    orphan: dict[str, Any],
    truncation: dict[str, Any],
    playback: dict[str, Any],
) -> dict[str, Any]:
    validations = list(concurrent["session_validation"].values())
    mkv_passed = all(
        item["video_segment_count"] >= 2
        and item["video_integrity_ok"]
        and item["video_keyframe_start_ok"]
        and item["video_segment_boundary_ok"]
        and item["overlap_count"] == 0
        for item in validations
    )
    audio_passed = all(
        item["audio_segment_count"] >= 4
        and item["audio_format_ok"]
        and item["audio_regular_30s_ok"]
        and item["audio_tail_lt_30s_ok"]
        for item in validations
    )
    isolated_audio_passed = audio_block["isolation_passed"]
    playback_passed = (
        playback["derivative"]["exit_code"] == 0
        and playback["raw_range"]["status"] == 206
        and playback["chromium"]["ready"]
        and playback["chromium"]["screenshot_exists"]
    )
    recovery_passed = (
        child_kill["restart_passed"]
        and bool(network["gaps"])
        and orphan["orphan_recovery_passed"]
        and truncation["recovery_passed"]
    )
    return {
        "mkv_stream_copy_keyframe_segments": {
            "status": "PASS" if mkv_passed else "FAIL",
            "evidence": "5路并发，MKV stream copy，首包关键帧，60秒目标边界。",
        },
        "audio_16k_mono_pcm16_30s": {
            "status": "PASS" if audio_passed else "FAIL",
            "evidence": "按实际样本数验证常规30秒片与最后不足30秒尾片。",
        },
        "audio_bypass_isolation": {
            "status": "PARTIAL_PASS" if isolated_audio_passed else "FAIL",
            "evidence": (
                "同一 FFmpeg 多输出在音频 FIFO 输出阻塞时未隔离；"
                "独立监督音频旁路在阻塞时录像持续。建议选择独立旁路进程。"
                if not multi_output["isolation_passed"] and isolated_audio_passed
                else "需结合多输出和独立旁路结果评审。"
            ),
        },
        "failure_recovery": {
            "status": ("PARTIAL_PASS" if recovery_passed else "FAIL"),
            "evidence": (
                "FFmpeg kill、网络断流、Supervisor kill/孤儿清理及异常MKV恢复已验证；"
                "未执行真实容器重启，不能将容器生命周期记为PASS。"
            ),
        },
        "playback_and_seek": {
            "status": "PASS" if playback_passed else "FAIL",
            "evidence": "派生 MP4、HTTP Range 206、本机 Google Chrome 元数据/seek。",
        },
        "five_stream_isolation": {
            "status": "PASS" if concurrent["recording_during_block_ok"] else "FAIL",
            "evidence": "5路独立 run/segment，模拟后处理 SIGSTOP 期间继续录制。",
        },
    }


def run_poc(output: Path, main_duration_s: float, external_browser: bool) -> int:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    (output / "data").mkdir(exist_ok=True)
    (output / "raw").mkdir(exist_ok=True)
    (output / "evidence").mkdir(exist_ok=True)
    environment = capture_environment(output)
    store = StateStore(output / "data" / "poc01.sqlite")
    store.initialize()
    server, _thread = start_http_server(output)
    global _FARM_SERVER_STATE
    _FARM_SERVER_STATE = server.state
    port = int(server.server_address[1])
    base_url = f"http://127.0.0.1:{port}"
    farm = SourceFarm(output / "data" / "sources", base_url)
    farm.start()
    write_json(output / "raw" / "fixture-manifest.json", farm.fixture_manifest())
    try:
        concurrent = run_concurrent_capture(
            store=store,
            farm=farm,
            output=output,
            duration_s=main_duration_s,
        )
        multi_output = run_multi_output_block_test(farm, output)
        audio_block = run_independent_audio_block_test(farm, store, output)
        asr_availability = run_simulated_asr_availability_test(farm, output)
        child_kill = run_child_kill_and_file_recovery_test(farm, store, output)
        network = run_network_outage_test(farm, store, server, output)
        orphan = run_supervisor_orphan_test(farm, store, output)

        ch01_session = concurrent["sessions"]["ch01"]
        source_segments = select_playback_segments(store, ch01_session)
        if not source_segments:
            raise RuntimeError("no verified ch01 segment available for recovery/playback tests")
        truncation = run_controlled_truncation_recovery(source_segments[0], output)
        derivative = build_playback_sample(
            source_segments,
            output,
            output / "data" / "playback" / "concat.txt",
            output / "playback" / "sample.mp4",
        )
        page_path, page_url = write_browser_page(server, output)
        raw_range = raw_range_check(
            f"{base_url}/playback/sample.mp4",
            output / "raw" / "range-check.json",
        )
        chromium = (
            wait_for_external_browser(server, output, page_url)
            if external_browser
            else run_chromium_check(
                server,
                page_url,
                output / "data" / "browser-profile",
                output / "evidence",
            )
        )
        playback = {
            "page_path": str(page_path),
            "page_url": page_url,
            "derivative": derivative,
            "raw_range": raw_range,
            "chromium": chromium,
        }
        write_json(output / "raw" / "playback.json", playback)

        fixture_manifest_path = output / "raw" / "fixture-manifest.json"
        write_json(
            fixture_manifest_path,
            farm.fixture_manifest(),
        )
        source_exit_codes = farm.stop()
        write_http_requests(server, output)
        write_database_exports(store, output)
        conclusions = determine_conclusions(
            concurrent,
            multi_output,
            audio_block,
            child_kill,
            network,
            orphan,
            truncation,
            playback,
        )
        conclusions["media_seal_to_simulated_asr_task"] = {
            "status": "PASS" if asr_availability["passed"] else "FAIL",
            "evidence": (
                "稳定 WAV 校验、内容哈希和模拟任务 spool 使用原子 rename；不调用真实 ASR。"
            ),
        }
        summary = {
            "poc_id": "POC-01",
            "baseline_commit": "89c0579",
            "executed_at": utc_now(),
            "environment": environment,
            "authorization": environment["authorization"],
            "source_exit_codes": source_exit_codes,
            "concurrent_capture": concurrent,
            "multi_output_block": multi_output,
            "independent_audio_block": audio_block,
            "simulated_asr_availability": asr_availability,
            "child_kill": child_kill,
            "network_outage": network,
            "supervisor_orphan": orphan,
            "truncated_recovery": truncation,
            "playback": playback,
            "conclusions": conclusions,
            "not_tested": [
                "真实直播平台协议、鉴权、签名URL和平台限流",
                "真实ASR接口和计费",
                "真实容器 stop/start 重启",
                "72小时长跑",
            ],
        }
        write_json(output / "raw" / "summary.json", summary)
        statuses = {item["status"] for item in conclusions.values()}
        return 0 if "FAIL" not in statuses else 1
    finally:
        farm.stop()
        server.shutdown()
        server.server_close()


def main() -> int:
    args = parse_args()
    try:
        return run_poc(args.output, args.main_duration, args.external_browser)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
