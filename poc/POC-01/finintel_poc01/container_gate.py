from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from .commands import decode_check_command, ffprobe_json_command
from .manifest import compare_manifest_to_state
from .models import utc_now
from .state import StateStore
from .validation import validate_recorded_session


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the POC-01 Docker recovery gate")
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--main-segment-wait", type=float, default=72)
    parser.add_argument("--audio-test-duration", type=float, default=50)
    parser.add_argument("--keep-resources", action="store_true")
    return parser.parse_args()


def docker(
    *args: str,
    check: bool = True,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def append_trace(path: Path, phase: str, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {"occurred_at": utc_now(), "phase": phase, **payload}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def inspect_container(name: str) -> dict[str, Any]:
    result = docker("inspect", name)
    payload = json.loads(result.stdout)[0]
    state = payload["State"]
    return {
        "id": payload["Id"],
        "status": state.get("Status"),
        "running": state.get("Running"),
        "exit_code": state.get("ExitCode"),
        "oom_killed": state.get("OOMKilled"),
        "started_at": state.get("StartedAt"),
        "finished_at": state.get("FinishedAt"),
        "error": state.get("Error"),
        "image": payload["Image"],
        "restart_count": payload.get("RestartCount"),
    }


def exec_json(name: str, *module_args: str) -> dict[str, Any]:
    result = docker(
        "exec",
        name,
        "python",
        "-m",
        "finintel_poc01.container_collector",
        *module_args,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object from {name}")
    return payload


def wait_until(
    description: str,
    predicate: Any,
    timeout_s: float,
    interval_s: float = 1.0,
) -> Any:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except Exception as exc:
            last_error = exc
        time.sleep(interval_s)
    raise TimeoutError(f"{description} timed out after {timeout_s}s: {last_error}")


def gate_passed(
    phases: dict[str, Any],
    validation: dict[str, Any],
) -> bool:
    return bool(
        phases["normal_restart"]["runtime_epoch_changed"]
        and phases["normal_restart"]["upstream_source_connection_count"] == 1
        and phases["abnormal_restart"]["kill"] == 0
        and phases["abnormal_restart"]["killed_inspect"]["exit_code"] != 0
        and validation["all_hashes_match"]
        and validation["all_probe_ok"]
        and validation["all_decode_ok"]
        and validation["no_overlap"]
        and validation["manifest_clean"]
        and validation["run_indices_unique"]
        and validation["spool_segment_target_ok"]
        and validation["first_sealed_hashes_stable"]
        and validation["audio_task_validation"]["all_hashes_match"]
        and validation["audio_task_validation"]["all_pcm16_16k_mono"]
        and validation["audio_task_validation"]["all_sample_counts_match"]
        and validation["audio_task_validation"]["all_runs_mapped"]
        and all(
            phases[f"audio_{mode}"]["upstream_source_connection_count"] == 1
            and phases[f"audio_{mode}"]["audio_fault"]["video_alive_after_fault"]
            and phases[f"audio_{mode}"]["normal_and_tail_tasks_present"]
            and phases[f"audio_{mode}"]["audio_validation"]["all_hashes_match"]
            and phases[f"audio_{mode}"]["audio_validation"]["all_pcm16_16k_mono"]
            and phases[f"audio_{mode}"]["audio_validation"]["all_sample_counts_match"]
            and phases[f"audio_{mode}"]["audio_validation"]["all_runs_mapped"]
            for mode in ("block", "kill", "backlog")
        )
    )


def validate_audio_task_files(
    data_root: Path,
    session_id: str,
    tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    store = StateStore(data_root / "state" / "poc01.sqlite")
    runs = store.list_runs(session_id)
    run_by_name = {Path(str(run["output_dir"])).name: run for run in runs}
    checks: list[dict[str, Any]] = []
    for task in tasks:
        container_path = Path(str(task["path"]))
        host_path = data_root / container_path.relative_to("/data")
        sha = hashlib.sha256(host_path.read_bytes()).hexdigest()
        with wave.open(str(host_path), "rb") as handle:
            sample_rate = handle.getframerate()
            channels = handle.getnchannels()
            sample_width = handle.getsampwidth()
            sample_count = handle.getnframes()
        mapped_run = run_by_name.get(str(task["run_name"]))
        checks.append(
            {
                "task_path": str(host_path),
                "sha256_matches": sha == task["sha256"],
                "sample_rate": sample_rate,
                "channels": channels,
                "sample_width_bytes": sample_width,
                "sample_count": sample_count,
                "declared_sample_count": task["sample_count"],
                "duration_s": sample_count / sample_rate,
                "run_name": task["run_name"],
                "recording_run_id": mapped_run["id"] if mapped_run is not None else None,
                "run_index": mapped_run["run_index"] if mapped_run is not None else None,
            }
        )
    return {
        "task_count": len(checks),
        "checks": checks,
        "all_hashes_match": all(item["sha256_matches"] for item in checks),
        "all_pcm16_16k_mono": all(
            item["sample_rate"] == 16000
            and item["channels"] == 1
            and item["sample_width_bytes"] == 2
            for item in checks
        ),
        "all_sample_counts_match": all(
            item["sample_count"] == item["declared_sample_count"] for item in checks
        ),
        "all_runs_mapped": all(item["recording_run_id"] is not None for item in checks),
    }


class Gate:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.output = args.output.resolve()
        self.output.mkdir(parents=True, exist_ok=False)
        self.raw = self.output / "raw"
        self.raw.mkdir()
        self.trace_path = self.raw / "container-trace.jsonl"
        self.trace_path.write_text("", encoding="utf-8")
        suffix = uuid.uuid4().hex[:8]
        self.network = f"poc01-net-{suffix}"
        self.source_name = f"poc01-source-{suffix}"
        self.source_volume = f"poc01-source-{suffix}"
        self.main_name = f"poc01-collector-{suffix}"
        self.main_volume = f"poc01-main-{suffix}"
        self.audio_names: list[str] = []
        self.audio_volumes: list[str] = []
        self.containers: list[str] = []
        self.volumes: list[str] = []
        self.phase_results: dict[str, Any] = {}

    def setup(self) -> None:
        docker("network", "create", "--internal", self.network)
        docker("volume", "create", self.source_volume)
        docker("volume", "create", self.main_volume)
        self.volumes.extend([self.source_volume, self.main_volume])
        self.start_source()
        append_trace(
            self.trace_path,
            "setup",
            {
                "network": self.network,
                "source_container": self.source_name,
                "image": self.args.image,
                "image_inspect": self.image_environment(),
            },
        )

    def image_environment(self) -> dict[str, Any]:
        inspect = json.loads(docker("image", "inspect", self.args.image).stdout)[0]
        ffmpeg = docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            self.args.image,
            "ffmpeg",
            "-version",
        )
        ffprobe = docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            self.args.image,
            "ffprobe",
            "-version",
        )
        python = docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            self.args.image,
            "python",
            "--version",
        )
        return {
            "id": inspect["Id"],
            "repo_digests": inspect.get("RepoDigests", []),
            "architecture": inspect.get("Architecture"),
            "os": inspect.get("Os"),
            "ffmpeg": ffmpeg.stdout.splitlines()[0] if ffmpeg.stdout else "",
            "ffprobe": ffprobe.stdout.splitlines()[0] if ffprobe.stdout else "",
            "python": python.stdout.strip(),
        }

    def start_source(self) -> None:
        if self.source_name not in self.containers:
            docker(
                "run",
                "--detach",
                "--name",
                self.source_name,
                "--network",
                self.network,
                "--network-alias",
                "source",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",
                "--mount",
                f"type=volume,source={self.source_volume},target=/source-data",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "512",
                "--memory",
                "4g",
                "--cpus",
                "4",
                "--user",
                "10001:10001",
                "--stop-timeout",
                "30",
                "--env",
                "POC01_SOURCE_DURATION_SECONDS=900",
                self.args.image,
                "python",
                "-m",
                "finintel_poc01.container_source",
            )
            self.containers.append(self.source_name)
        elif inspect_container(self.source_name)["status"] != "running":
            docker("start", self.source_name)
        wait_until(
            "source health",
            lambda: (
                docker(
                    "exec",
                    self.source_name,
                    "python",
                    "-m",
                    "finintel_poc01.container_source",
                    "--health",
                    check=False,
                ).returncode
                == 0
            ),
            90,
        )
        append_trace(
            self.trace_path,
            "source",
            {"container": self.source_name, "inspect": inspect_container(self.source_name)},
        )

    def create_collector(
        self,
        name: str,
        volume: str,
        session_id: str,
        audio_fault: str,
    ) -> None:
        docker("volume", "create", volume)
        self.volumes.append(volume)
        fault_duration = 18 if audio_fault in {"block", "backlog"} else 2
        docker(
            "run",
            "--detach",
            "--name",
            name,
            "--network",
            self.network,
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--mount",
            f"type=volume,source={volume},target=/data",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "3g",
            "--cpus",
            "3",
            "--user",
            "10001:10001",
            "--stop-timeout",
            "30",
            "--env",
            f"POC01_SESSION_ID={session_id}",
            "--env",
            "POC01_CHANNEL_ID=ch01",
            "--env",
            "POC01_SOURCE_URL=http://source:8080/data/sources/ch01/index.m3u8",
            "--env",
            "POC01_SPOOL_SEGMENT_SECONDS=6",
            "--env",
            f"POC01_AUDIO_FAULT={audio_fault}",
            "--env",
            "POC01_AUDIO_FAULT_AT_SECONDS=20",
            "--env",
            f"POC01_AUDIO_FAULT_DURATION_SECONDS={fault_duration}",
            self.args.image,
            "python",
            "-m",
            "finintel_poc01.container_collector",
        )
        self.containers.append(name)
        self.wait_ready(name)

    def wait_ready(self, name: str) -> None:
        wait_until(
            f"{name} ready",
            lambda: exec_json(name, "--files")["runtime_epoch"],
            30,
        )

    def files(self, name: str) -> dict[str, Any]:
        return exec_json(name, "--files")

    def status(self, name: str) -> dict[str, Any]:
        return exec_json(name, "--status")

    def wait_video_count(self, name: str, expected: int, timeout_s: float) -> dict[str, Any]:
        def enough() -> dict[str, Any] | None:
            payload = self.files(name)
            return payload if payload["video_mkv_count"] >= expected else None

        payload = wait_until(
            f"{name} video count {expected}",
            enough,
            timeout_s,
        )
        if not isinstance(payload, dict):
            raise TypeError(f"unexpected video count payload for {name}")
        return payload

    def stop_collector(self, name: str) -> dict[str, Any]:
        result = docker("stop", "--time", "30", name, check=False, timeout=45)
        inspect = inspect_container(name)
        append_trace(
            self.trace_path,
            "normal_stop",
            {
                "container": name,
                "docker_exit": result.returncode,
                "stderr": result.stderr,
                "inspect": inspect,
            },
        )
        return {"docker_exit": result.returncode, "inspect": inspect}

    def start_collector(self, name: str) -> dict[str, Any]:
        result = docker("start", name)
        self.wait_ready(name)
        inspect = inspect_container(name)
        append_trace(
            self.trace_path,
            "restart",
            {"container": name, "docker_exit": result.returncode, "inspect": inspect},
        )
        return inspect

    def process_commands(self, name: str) -> list[str]:
        result = docker("exec", name, "ps", "-eo", "pid=,args=")
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def normal_restart_phase(self) -> dict[str, Any]:
        print("PHASE normal_restart", flush=True)
        self.create_collector(
            self.main_name,
            self.main_volume,
            "container-normal-restart",
            "normal",
        )
        first_files = self.wait_video_count(self.main_name, 2, 110)
        first_video_files = [item for item in first_files["files"] if item["kind"] == "video_mkv"]
        first_sealed_hashes = self.hash_video_files(
            self.main_name,
            first_video_files[:-1],
        )
        process_commands = self.process_commands(self.main_name)
        source_connection_count = sum(
            "http://source:8080" in command for command in process_commands
        )
        first_epoch = self.files(self.main_name)["runtime_epoch"]
        first_live_status = self.status(self.main_name)
        first_stop = self.stop_collector(self.main_name)
        self.start_collector(self.main_name)
        second_epoch = self.files(self.main_name)["runtime_epoch"]
        recovered_status = self.status(self.main_name)
        initial_run_indices = [run["run_index"] for run in recovered_status["runs"]]
        time.sleep(self.args.main_segment_wait)
        second_files = self.files(self.main_name)
        second_stop = self.stop_collector(self.main_name)
        result = {
            "first_files": first_files,
            "first_sealed_hashes": first_sealed_hashes,
            "first_stop": first_stop,
            "first_live_status": first_live_status,
            "first_runtime_epoch": first_epoch,
            "second_runtime_epoch": second_epoch,
            "runtime_epoch_changed": first_epoch != second_epoch,
            "recovered_status_after_restart": recovered_status,
            "initial_run_indices_after_restart": initial_run_indices,
            "second_files": second_files,
            "second_stop": second_stop,
            "process_commands": process_commands,
            "upstream_source_connection_count": source_connection_count,
        }
        self.phase_results["normal_restart"] = result
        append_trace(self.trace_path, "normal_restart", result)
        print("PASS normal_restart", flush=True)
        return result

    def abnormal_restart_phase(self) -> dict[str, Any]:
        print("PHASE abnormal_restart", flush=True)
        self.start_collector(self.main_name)
        self.status(self.main_name)
        time.sleep(15)
        kill = docker(
            "kill",
            "--signal",
            "SIGKILL",
            self.main_name,
            check=False,
            timeout=30,
        )
        killed_inspect = inspect_container(self.main_name)
        append_trace(
            self.trace_path,
            "abnormal_kill",
            {
                "container": self.main_name,
                "docker_exit": kill.returncode,
                "inspect": killed_inspect,
            },
        )
        time.sleep(3)
        restart = self.start_collector(self.main_name)
        recovered_status = self.status(self.main_name)
        time.sleep(self.args.main_segment_wait)
        final_files = self.files(self.main_name)
        stopped = self.stop_collector(self.main_name)
        result = {
            "kill": kill.returncode,
            "killed_inspect": killed_inspect,
            "restart": restart,
            "recovered_status": recovered_status,
            "final_files": final_files,
            "normal_stop": stopped,
        }
        self.phase_results["abnormal_restart"] = result
        append_trace(self.trace_path, "abnormal_restart", result)
        print("PASS abnormal_restart", flush=True)
        return result

    def source_interruption_phase(self) -> dict[str, Any]:
        print("PHASE source_interruption", flush=True)
        self.start_collector(self.main_name)
        time.sleep(12)
        pause_result = docker("pause", self.source_name, check=False, timeout=30)
        source_paused_at = time.time()
        collector_stop = self.stop_collector(self.main_name)
        time.sleep(8)
        unpause_result = docker("unpause", self.source_name, check=False, timeout=30)
        source_unavailable_s = time.time() - source_paused_at
        self.start_source()
        self.start_collector(self.main_name)
        time.sleep(40)
        final_files = self.files(self.main_name)
        collector_stop_after = self.stop_collector(self.main_name)
        result = {
            "collector_stop": collector_stop,
            "source_pause_exit": pause_result.returncode,
            "source_unpause_exit": unpause_result.returncode,
            "source_unavailable_s": source_unavailable_s,
            "final_files": final_files,
            "collector_stop_after": collector_stop_after,
        }
        self.phase_results["source_interruption"] = result
        append_trace(self.trace_path, "source_interruption", result)
        print("PASS source_interruption", flush=True)
        return result

    def audio_fault_phase(self, mode: str) -> dict[str, Any]:
        print(f"PHASE audio_{mode}", flush=True)
        name = f"poc01-audio-{mode}-{uuid.uuid4().hex[:6]}"
        volume = f"poc01-audio-{mode}-{uuid.uuid4().hex[:6]}"
        session_id = f"container-audio-{mode}"
        self.audio_names.append(name)
        self.audio_volumes.append(volume)
        self.create_collector(name, volume, session_id, mode)
        time.sleep(self.args.audio_test_duration)
        commands = self.process_commands(name)
        files_before_stop = self.files(name)
        stopped = self.stop_collector(name)
        data_dir = self.copy_data(name, self.output / "data" / f"audio-{mode}")
        audio_fault = json.loads(
            (data_dir / "evidence" / "audio-fault.json").read_text(encoding="utf-8")
        )
        tasks = sorted((data_dir / "audio" / session_id).glob("task-*.json"))
        task_payloads = [json.loads(task.read_text(encoding="utf-8")) for task in tasks]
        audio_validation = validate_audio_task_files(data_dir, session_id, task_payloads)
        result = {
            "mode": mode,
            "files_before_stop": files_before_stop,
            "process_commands": commands,
            "upstream_source_connection_count": sum(
                "http://source:8080" in command for command in commands
            ),
            "stop": stopped,
            "audio_fault": audio_fault,
            "audio_tasks": task_payloads,
            "audio_validation": audio_validation,
            "task_count": len(task_payloads),
            "normal_and_tail_tasks_present": (
                len(task_payloads) >= 2
                and any(float(task["duration_s"]) >= 29.5 for task in task_payloads)
                and any(float(task["duration_s"]) < 30 for task in task_payloads)
            ),
        }
        self.phase_results[f"audio_{mode}"] = result
        append_trace(self.trace_path, f"audio_{mode}", result)
        print(f"PASS audio_{mode}", flush=True)
        return result

    def hash_video_files(
        self,
        name: str,
        files: list[dict[str, Any]],
    ) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for item in files:
            result = docker("exec", name, "sha256sum", str(item["path"]))
            hashes[str(item["path"])] = result.stdout.split()[0]
        return hashes

    def copy_data(self, name: str, destination: Path) -> Path:
        if destination.exists():
            raise FileExistsError(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        docker("cp", f"{name}:/data", str(destination))
        return destination

    def collect_logs(self, name: str, path: Path) -> str:
        result = docker("logs", name, check=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result.stdout + result.stderr, encoding="utf-8")
        return str(path)

    def copy_main_evidence(self) -> Path:
        self.collect_logs(self.main_name, self.raw / "collector.stdout.log")
        self.collect_logs(self.source_name, self.raw / "source.stdout.log")
        return self.copy_data(self.main_name, self.output / "data" / "main")

    def validate_copied_data(self, main_data: Path) -> dict[str, Any]:
        store = StateStore(main_data / "state" / "poc01.sqlite")
        store.initialize()
        session_id = "container-normal-restart"
        status: dict[str, Any] = {
            "session": store.get_session(session_id),
            "runs": store.list_runs(session_id),
            "segments": store.list_segments(session_id),
            "gaps": store.list_gaps(session_id),
            "validation": validate_recorded_session(store, session_id),
            "manifest_compare": compare_manifest_to_state(
                store,
                session_id,
                main_data / "manifests" / f"{session_id}.json",
            ),
        }
        segment_checks = []
        for segment in status["segments"]:
            container_path = Path(str(segment["path"]))
            relative = container_path.relative_to("/data")
            host_path = main_data / relative
            sha = hashlib.sha256(host_path.read_bytes()).hexdigest()
            probe = subprocess.run(
                ffprobe_json_command(host_path),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            decode = subprocess.run(
                decode_check_command(host_path),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=180,
            )
            segment_checks.append(
                {
                    "segment_id": segment["id"],
                    "kind": segment["kind"],
                    "path": str(host_path),
                    "sha256_matches": sha == segment["sha256"],
                    "ffprobe_exit": probe.returncode,
                    "decode_exit": decode.returncode,
                }
            )
        status["file_checks"] = segment_checks
        status["all_hashes_match"] = all(item["sha256_matches"] for item in segment_checks)
        status["all_probe_ok"] = all(item["ffprobe_exit"] == 0 for item in segment_checks)
        status["all_decode_ok"] = all(item["decode_exit"] == 0 for item in segment_checks)
        status["no_overlap"] = status["validation"]["overlap_count"] == 0
        manifest_payload = json.loads(
            (main_data / "manifests" / f"{session_id}.json").read_text(encoding="utf-8")
        )
        manifest_missing_on_host = []
        for item in manifest_payload.get("files", []):
            container_path = Path(str(item["path"]))
            try:
                relative = container_path.relative_to("/data")
            except ValueError:
                manifest_missing_on_host.append(str(container_path))
                continue
            if not (main_data / relative).is_file():
                manifest_missing_on_host.append(str(container_path))
        status["manifest_compare"]["container_paths_checked_on_host"] = status[
            "manifest_compare"
        ].pop("missing_from_disk")
        status["manifest_compare"]["missing_from_disk"] = manifest_missing_on_host
        status["manifest_missing_on_host"] = manifest_missing_on_host
        status["manifest_clean"] = (
            status["manifest_compare"]["manifest_existed"]
            and not status["manifest_compare"]["missing_from_manifest"]
            and not status["manifest_compare"]["manifest_paths_without_db"]
            and not manifest_missing_on_host
        )
        status["run_indices"] = [run["run_index"] for run in status["runs"]]
        status["run_indices_unique"] = len(status["run_indices"]) == len(set(status["run_indices"]))
        spool_lengths: list[float] = []
        for playlist in (main_data / "recordings" / session_id).glob("run-*/spool/segments.csv"):
            rows = playlist.read_text(encoding="utf-8").splitlines()
            run_lengths: list[float] = []
            for row in rows:
                if not row:
                    continue
                spool_path = playlist.parent / row.split(",", 1)[0]
                probe = subprocess.run(
                    ffprobe_json_command(spool_path),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if probe.returncode == 0:
                    duration = json.loads(probe.stdout)["format"].get("duration")
                    if duration is not None:
                        run_lengths.append(float(duration))
            spool_lengths.extend(run_lengths[:-1])
        status["spool_segment_lengths_s"] = spool_lengths
        status["spool_segment_target_ok"] = bool(spool_lengths) and all(
            5.5 <= duration <= 6.5 for duration in spool_lengths
        )
        write_json(self.raw / "main-validation.json", status)
        initial_hashes = self.phase_results["normal_restart"]["first_sealed_hashes"]
        copied_by_container_path = {
            str(segment["path"]): next(
                item["path"]
                for item in status["file_checks"]
                if item["segment_id"] == segment["id"]
            )
            for segment in status["segments"]
        }
        stable_hashes = {}
        for container_path, expected_hash in initial_hashes.items():
            mapped_host_path = copied_by_container_path.get(container_path)
            stable_hashes[container_path] = (
                mapped_host_path is not None
                and hashlib.sha256(Path(mapped_host_path).read_bytes()).hexdigest() == expected_hash
            )
        status["first_sealed_hash_stability"] = stable_hashes
        status["first_sealed_hashes_stable"] = bool(stable_hashes) and all(stable_hashes.values())
        main_audio_tasks = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((main_data / "audio" / session_id).glob("task-*.json"))
        ]
        status["audio_task_validation"] = validate_audio_task_files(
            main_data,
            session_id,
            main_audio_tasks,
        )
        write_json(self.raw / "main-validation.json", status)
        return status

    def _can_exec(self, name: str) -> bool:
        return bool(inspect_container(name)["status"] == "running")

    def cleanup(self) -> None:
        for name in reversed(self.containers):
            docker("rm", "--force", name, check=False, timeout=30)
        for volume in reversed(self.volumes):
            docker("volume", "rm", volume, check=False, timeout=30)
        docker("network", "rm", self.network, check=False, timeout=30)

    def run(self) -> int:
        try:
            self.setup()
            self.normal_restart_phase()
            self.abnormal_restart_phase()
            self.source_interruption_phase()
            for mode in ("block", "kill", "backlog"):
                self.audio_fault_phase(mode)
            main_data = self.copy_main_evidence()
            validation = self.validate_copied_data(main_data)
            result = {
                "gate": "POC-01-container-recovery",
                "executed_at": utc_now(),
                "image": self.args.image,
                "phases": self.phase_results,
                "main_validation": validation,
                "network": self.network,
                "containers": self.containers,
                "volumes": self.volumes,
                "cleanup_requested": not self.args.keep_resources,
            }
            passed = gate_passed(self.phase_results, validation)
            result["passed"] = passed
            write_json(self.output / "container-gate-summary.json", result)
            return 0 if passed else 1
        finally:
            if not self.args.keep_resources:
                self.cleanup()


def main() -> int:
    args = parse_args()
    gate = Gate(args)
    return gate.run()


if __name__ == "__main__":
    raise SystemExit(main())
