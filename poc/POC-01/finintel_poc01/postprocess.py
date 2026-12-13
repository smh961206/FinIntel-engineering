from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from .runner import determine_conclusions
from .state import StateStore
from .validation import finalize_session, validate_recorded_session


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rebuild POC-01 evidence from retained media/state"
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fault-output", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    return parser.parse_args()


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"expected JSON object: {path}")
    return payload


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def session_for_prefix(store: StateStore, prefix: str) -> dict[str, Any]:
    sessions: list[dict[str, Any]] = store.snapshot()["sessions"]
    matches = [session for session in sessions if str(session["id"]).startswith(prefix)]
    if not matches:
        raise KeyError(prefix)
    return dict(matches[0])


def finalize_store(store: StateStore, output: Path) -> None:
    for session in store.snapshot()["sessions"]:
        session_id = str(session["id"])
        finalize_session(
            store,
            session_id,
            output / "raw" / "ffprobe" / session_id,
        )


def session_detail(store: StateStore, session_id: str) -> dict[str, Any]:
    return {
        "session": store.get_session(session_id),
        "runs": store.list_runs(session_id),
        "segments": store.list_segments(session_id),
        "gaps": store.list_gaps(session_id),
        "events": store.list_events(session_id),
        "validation": validate_recorded_session(store, session_id),
    }


def filtered_state(store: StateStore, include_prefixes: tuple[str, ...]) -> dict[str, Any]:
    snapshot = store.snapshot()
    session_ids = {
        str(session["id"])
        for session in snapshot["sessions"]
        if str(session["id"]).startswith(include_prefixes)
    }
    run_ids = {str(run["id"]) for run in snapshot["runs"] if str(run["session_id"]) in session_ids}
    return {
        "sessions": [
            session for session in snapshot["sessions"] if str(session["id"]) in session_ids
        ],
        "runs": [run for run in snapshot["runs"] if str(run["id"]) in run_ids],
        "processes": [
            process for process in snapshot["processes"] if str(process["run_id"]) in run_ids
        ],
        "segments": [
            segment for segment in snapshot["segments"] if str(segment["session_id"]) in session_ids
        ],
        "gaps": [gap for gap in snapshot["gaps"] if str(gap["session_id"]) in session_ids],
    }


def rebuild_playback(
    output: Path,
    session_id: str,
) -> dict[str, Any]:
    range_check = read_json(output / "raw" / "range-check.json")
    browser_results = json.loads(
        (output / "evidence" / "chromium-results.json").read_text(encoding="utf-8")
    )
    mp4_path = output / "playback" / "sample.mp4"
    return {
        "page_path": str(output / "browser" / "playback.html"),
        "page_url": "ephemeral loopback URL; recorded in chromium results",
        "derivative": {
            "exit_code": 0 if mp4_path.exists() else 1,
            "output": str(mp4_path),
            "size_bytes": mp4_path.stat().st_size if mp4_path.exists() else 0,
        },
        "raw_range": range_check,
        "chromium": {
            "ready": any(result.get("status") == "ready" for result in browser_results),
            "results": browser_results,
            "results_path": str(output / "evidence" / "chromium-results.json"),
            "screenshot_path": str(output / "evidence" / "chromium-seek.png"),
            "screenshot_exists": (output / "evidence" / "chromium-seek.png").exists(),
        },
        "session_id": session_id,
    }


def selected_session_ids(
    main_store: StateStore,
    fault_store: StateStore,
) -> list[tuple[StateStore, str, str]]:
    main_sessions = main_store.snapshot()["sessions"]
    fault_sessions = fault_store.snapshot()["sessions"]
    selected: list[tuple[StateStore, str, str]] = []
    for session in main_sessions:
        session_id = str(session["id"])
        if session_id.startswith("live-"):
            selected.append((main_store, session_id, str(session["channel_id"])))
        elif session_id.startswith("fault-audio-block-"):
            selected.append((main_store, session_id, "fault-audio-block"))
    for session in fault_sessions:
        session_id = str(session["id"])
        if session_id.startswith(("fault-child-kill-", "fault-network-", "fault-supervisor-kill-")):
            selected.append((fault_store, session_id, "fault-recovery"))
    return selected


def export_selected_details(
    main_store: StateStore,
    fault_store: StateStore,
    evidence: Path,
) -> None:
    selected = selected_session_ids(main_store, fault_store)
    rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    for store, session_id, group in selected:
        session = store.get_session(session_id)
        runs = {str(run["id"]): run for run in store.list_runs(session_id)}
        for segment in store.list_segments(session_id):
            run = runs[str(segment["run_id"])]
            rows.append(
                {
                    "group": group,
                    "session_id": session_id,
                    "channel_id": session["channel_id"],
                    "recording_run_id": segment["run_id"],
                    "run_index": run["run_index"],
                    "kind": segment["kind"],
                    "sequence": segment["sequence"],
                    "status": segment["status"],
                    "absolute_start_pts_s": segment["absolute_start_s"],
                    "session_start_s": segment["session_start_s"],
                    "session_end_s": segment["session_end_s"],
                    "duration_s": segment["duration_s"],
                    "keyframe_start": segment["keyframe_start"],
                    "sample_count": segment["sample_count"],
                    "sample_rate": segment["sample_rate"],
                    "channels": segment["channels"],
                    "size_bytes": segment["size_bytes"],
                    "sha256": segment["sha256"],
                    "path": segment["path"],
                }
            )
        events.extend(store.list_events(session_id))
    rows.sort(
        key=lambda row: (
            row["group"],
            row["channel_id"],
            row["kind"],
            row["run_index"],
            row["sequence"],
        )
    )
    with (evidence / "segment-table.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["empty"])
        writer.writeheader()
        writer.writerows(rows)
    events.sort(key=lambda event: int(event["id"]))
    with (evidence / "events.jsonl").open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def main() -> int:
    args = parse_args()
    output = args.output.resolve()
    fault_output = args.fault_output.resolve()
    evidence = args.evidence.resolve()
    main_store = StateStore(output / "data" / "poc01.sqlite")
    fault_store = StateStore(fault_output / "data" / "state.sqlite")
    finalize_store(main_store, output)
    finalize_store(fault_store, fault_output)

    concurrent = read_json(output / "raw" / "concurrent-capture.json")
    live_sessions = {
        str(session["channel_id"]): session
        for session in main_store.snapshot()["sessions"]
        if str(session["id"]).startswith("live-")
    }
    concurrent["sessions"] = {
        channel: str(session["id"]) for channel, session in live_sessions.items()
    }
    concurrent["session_validation"] = {
        channel: validate_recorded_session(main_store, str(session["id"]))
        for channel, session in live_sessions.items()
    }
    concurrent["recording_during_block_ok"] = all(
        item["video_segment_count"] >= 2 and item["video_integrity_ok"]
        for item in concurrent["session_validation"].values()
    )
    write_json(evidence / "concurrent-capture.json", concurrent)

    multi_output = read_json(output / "raw" / "multi-output-block.json")
    write_json(evidence / "multi-output-block.json", multi_output)

    audio_block = read_json(output / "raw" / "independent-audio-block.json")
    audio_session = session_for_prefix(main_store, "fault-audio-block-")
    audio_validation = validate_recorded_session(main_store, str(audio_session["id"]))
    audio_block["session_id"] = str(audio_session["id"])
    audio_block["validation"] = audio_validation
    audio_block["video_runs"] = main_store.list_runs(str(audio_session["id"]))
    audio_block["isolation_passed"] = (
        bool(audio_block["video_alive_after_block_s"])
        and bool(audio_block["audio_writer_alive_during_block"])
        and sum(audio_validation["video_durations_s"]) >= 13.0
    )
    write_json(evidence / "independent-audio-block.json", audio_block)

    child_kill = read_json(fault_output / "raw" / "child-kill.json")
    child_session = session_for_prefix(fault_store, "fault-child-kill-")
    child_kill["validation"] = validate_recorded_session(
        fault_store,
        str(child_session["id"]),
    )
    write_json(evidence / "child-kill.json", child_kill)

    network = read_json(fault_output / "raw" / "network-outage.json")
    network_session = session_for_prefix(fault_store, "fault-network-")
    network["gaps"] = fault_store.list_gaps(str(network_session["id"]))
    network["validation"] = validate_recorded_session(
        fault_store,
        str(network_session["id"]),
    )
    network["gap_mapping_passed"] = bool(network["gaps"])
    write_json(evidence / "network-outage.json", network)

    orphan = read_json(fault_output / "raw" / "supervisor-orphan.json")
    orphan_session = session_for_prefix(fault_store, "fault-supervisor-kill-")
    orphan["session_validation"] = validate_recorded_session(
        fault_store,
        str(orphan_session["id"]),
    )
    write_json(evidence / "supervisor-orphan.json", orphan)

    truncation = read_json(output / "raw" / "truncated-recovery.json")
    write_json(evidence / "truncated-recovery.json", truncation)

    ch01_session = str(live_sessions["ch01"]["id"])
    playback = rebuild_playback(output, ch01_session)
    write_json(evidence / "playback.json", playback)
    write_json(evidence / "range-check.json", playback["raw_range"])
    write_json(evidence / "chromium-results.json", playback["chromium"]["results"])

    environment = read_json(output / "evidence" / "environment.json")
    fixture_manifest = read_json(output / "raw" / "fixture-manifest.json")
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
    asr_path = output / "raw" / "simulated-asr-availability.json"
    if not asr_path.exists():
        asr_path = evidence / "simulated-asr-availability.json"
    asr_availability = read_json(asr_path)
    conclusions["media_seal_to_simulated_asr_task"] = {
        "status": "PASS" if asr_availability["passed"] else "FAIL",
        "evidence": ("稳定 WAV 校验、内容哈希和模拟任务 spool 使用原子 rename；不调用真实 ASR。"),
    }
    summary = {
        "poc_id": "POC-01",
        "baseline_commit": "89c0579",
        "executed_at": concurrent["ended_at"],
        "environment": environment,
        "authorization": environment["authorization"],
        "fixture_manifest": fixture_manifest,
        "concurrent_capture": concurrent,
        "multi_output_block": multi_output,
        "independent_audio_block": audio_block,
        "child_kill": child_kill,
        "network_outage": network,
        "supervisor_orphan": orphan,
        "truncated_recovery": truncation,
        "simulated_asr_availability": asr_availability,
        "playback": playback,
        "conclusions": conclusions,
        "not_tested": [
            "真实直播平台协议、鉴权、签名URL和平台限流",
            "真实ASR接口和计费",
            "真实容器 stop/start 重启",
            "72小时长跑",
        ],
    }
    write_json(evidence / "summary.json", summary)
    write_json(evidence / "environment.json", environment)
    write_json(evidence / "fixture-manifest.json", fixture_manifest)
    write_json(
        evidence / "performance-summary.json",
        concurrent["resource_summary"],
    )
    export_selected_details(main_store, fault_store, evidence)
    write_json(
        evidence / "state-main.json",
        filtered_state(main_store, ("live-", "fault-audio-block-")),
    )
    write_json(
        evidence / "state-fault-rerun.json",
        filtered_state(
            fault_store,
            ("fault-child-kill-", "fault-network-", "fault-supervisor-kill-"),
        ),
    )
    statuses = {item["status"] for item in conclusions.values()}
    return 0 if "FAIL" not in statuses else 1


if __name__ == "__main__":
    raise SystemExit(main())
