from __future__ import annotations

import csv
import hashlib
import json
import re
import subprocess
import wave
from collections import defaultdict
from pathlib import Path
from typing import Any

from .commands import (
    AUDIO_SEGMENT_SECONDS,
    VIDEO_SEGMENT_SECONDS,
    decode_check_command,
    ffprobe_json_command,
    ffprobe_video_packets_command,
    recover_mkv_command,
)
from .models import SegmentRow
from .state import StateStore

VIDEO_NAME_PATTERN = re.compile(r"video-(\d+)\.mkv$")
AUDIO_NAME_PATTERN = re.compile(r"audio-(\d+)\.wav$")


def run_capture(argv: list[str], timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_segment_csv(path: Path) -> dict[str, tuple[float, float]]:
    if not path.exists():
        return {}
    result: dict[str, tuple[float, float]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.reader(handle):
            if len(row) < 3:
                continue
            try:
                start = float(row[-2])
                end = float(row[-1])
            except ValueError:
                continue
            result[Path(row[0]).name] = (start, end)
    return result


def video_packet_metrics(
    path: Path,
    detail_path: Path,
) -> tuple[float, float, bool] | None:
    result = run_capture(ffprobe_video_packets_command(path))
    detail_path.write_text(result.stdout or result.stderr, encoding="utf-8")
    if result.returncode != 0:
        return None
    try:
        packets = json.loads(result.stdout).get("packets", [])
    except json.JSONDecodeError:
        return None
    if not packets:
        return None
    timing: list[tuple[float, float]] = []
    for packet in packets:
        pts_text = packet.get("pts_time")
        if pts_text is None:
            continue
        pts = float(pts_text)
        packet_duration = float(packet.get("duration_time") or 0.0)
        timing.append((pts, max(0.0, packet_duration)))
    if not timing:
        return None
    started = min(pts for pts, _duration in timing)
    ended = max(pts + duration for pts, duration in timing)
    if ended <= started:
        return None
    keyframe = "K" in str(packets[0].get("flags", ""))
    return started, ended - started, keyframe


def probe_media(path: Path, detail_path: Path) -> tuple[dict[str, Any] | None, str]:
    result = run_capture(ffprobe_json_command(path))
    detail_path.write_text(result.stdout or result.stderr, encoding="utf-8")
    if result.returncode != 0:
        return None, "PROBE_FAILED"
    try:
        return json.loads(result.stdout), "PROBED"
    except json.JSONDecodeError:
        return None, "PROBE_JSON_INVALID"


def _format_metrics(payload: dict[str, Any]) -> tuple[float, float] | None:
    streams = payload.get("streams", [])
    video_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    format_info = payload.get("format", {})
    start = video_stream.get("start_time") if video_stream else format_info.get("start_time")
    duration = format_info.get("duration")
    if duration is None and video_stream:
        duration = video_stream.get("duration")
    if start is None or duration is None:
        return None
    numeric_start = float(start)
    numeric_duration = float(duration)
    if numeric_duration <= 0.05:
        return None
    return numeric_start, numeric_duration


def _recover_video_if_needed(
    path: Path,
    detail_dir: Path,
    store: StateStore,
    session_id: str,
    run_id: str,
) -> tuple[Path, dict[str, Any] | None, str, dict[str, Any] | None]:
    detail_path = detail_dir / f"{path.stem}.ffprobe.json"
    payload, status = probe_media(path, detail_path)
    if payload is not None and _format_metrics(payload) is not None:
        return path, payload, status, None
    recovered = path.with_name(f"{path.stem}.recovered.mkv")
    recovery_detail = detail_dir / f"{path.stem}.recovery.json"
    if recovered.exists():
        recovered_payload, recovered_status = probe_media(
            recovered,
            detail_dir / f"{path.stem}.recovered.ffprobe.json",
        )
        if recovered_payload is not None and _format_metrics(recovered_payload) is not None:
            return recovered, recovered_payload, f"RECOVERED_EXISTING_{recovered_status}", None
    result = run_capture(recover_mkv_command(path, recovered))
    recovery_detail.write_text(
        json.dumps(
            {
                "source": str(path),
                "recovered": str(recovered),
                "exit_code": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    if result.returncode == 0:
        recovered_payload, recovered_status = probe_media(
            recovered,
            detail_dir / f"{path.stem}.recovered.ffprobe.json",
        )
        if recovered_payload is not None and _format_metrics(recovered_payload) is not None:
            event = {
                "source": str(path),
                "recovered": str(recovered),
                "detail": str(recovery_detail),
            }
            store.add_event("PARTIAL_MKV_RECOVERED", event, session_id, run_id)
            return recovered, recovered_payload, f"RECOVERED_{recovered_status}", event
    store.add_event(
        "PARTIAL_MKV_RECOVERY_FAILED",
        {"source": str(path), "detail": str(recovery_detail)},
        session_id,
        run_id,
    )
    return path, None, "UNRECOVERABLE", None


def finalize_video_run(
    store: StateStore,
    session_id: str,
    run: dict[str, Any],
    detail_dir: Path,
) -> list[dict[str, Any]]:
    run_id = str(run["id"])
    output_dir = Path(run["output_dir"])
    detail_dir.mkdir(parents=True, exist_ok=True)
    ranges = read_segment_csv(output_dir / "segments.csv")
    paths = sorted(output_dir.glob("video-*.mkv"))
    paths = [path for path in paths if ".recovered." not in path.name]
    stored: list[dict[str, Any]] = []
    for path in paths:
        match = VIDEO_NAME_PATTERN.search(path.name)
        sequence = int(match.group(1)) if match else len(stored)
        relative_start, relative_end = ranges.get(path.name, (0.0, 0.0))
        media_path, payload, probe_status, recovery = _recover_video_if_needed(
            path,
            detail_dir,
            store,
            session_id,
            run_id,
        )
        if payload is None:
            store.add_event(
                "VIDEO_SEGMENT_INVALID",
                {
                    "path": str(path),
                    "probe_status": probe_status,
                    "recovery": recovery,
                },
                session_id,
                run_id,
            )
            continue
        metrics = _format_metrics(payload)
        if metrics is None:
            continue
        absolute_start, duration = metrics
        if relative_end <= relative_start:
            relative_end = relative_start + duration
        keyframe_path = detail_dir / f"{path.stem}.packets.json"
        packet_metrics = video_packet_metrics(media_path, keyframe_path)
        if packet_metrics is None:
            store.add_event(
                "VIDEO_PACKET_TIMING_INVALID",
                {"path": str(media_path), "detail": str(keyframe_path)},
                session_id,
                run_id,
            )
            continue
        absolute_start, duration, keyframe_start = packet_metrics
        if media_path != path:
            original_metrics = video_packet_metrics(
                path,
                detail_dir / f"{path.stem}.original.packets.json",
            )
            if original_metrics is not None:
                absolute_start += original_metrics[0] - packet_metrics[0]
        decode_result = run_capture(decode_check_command(media_path), timeout=180)
        status = "VERIFIED" if decode_result.returncode == 0 else "PARTIAL"
        if decode_result.stderr.strip():
            (detail_dir / f"{path.stem}.decode.stderr.txt").write_text(
                decode_result.stderr,
                encoding="utf-8",
            )
        segment = SegmentRow(
            path=str(media_path),
            relative_start_s=relative_start,
            relative_end_s=relative_end,
            absolute_start_s=absolute_start,
            duration_s=duration,
            size_bytes=media_path.stat().st_size,
            sha256=sha256_file(media_path),
            status=status,
            keyframe_start=keyframe_start,
            detail_path=str(detail_dir / f"{path.stem}.ffprobe.json"),
        )
        store.upsert_segment(session_id, run_id, "video", sequence, segment)
        stored.append(
            {
                **segment.__dict__,
                "sequence": sequence,
                "probe_status": probe_status,
                "recovery": recovery,
                "decode_exit_code": decode_result.returncode,
            }
        )
    video_segments = [
        segment
        for segment in store.list_segments(session_id, "video")
        if segment["run_id"] == run_id
    ]
    if video_segments:
        starts = [float(segment["absolute_start_s"]) for segment in video_segments]
        ends = [
            float(segment["absolute_start_s"]) + float(segment["duration_s"])
            for segment in video_segments
        ]
        store.update_run_media_bounds(run_id, min(starts), max(ends))
    return stored


def finalize_audio_run(
    store: StateStore,
    session_id: str,
    run: dict[str, Any],
    detail_dir: Path,
    video_run_start_pts: float | None,
) -> list[dict[str, Any]]:
    run_id = str(run["id"])
    output_dir = Path(run["output_dir"])
    detail_dir.mkdir(parents=True, exist_ok=True)
    ranges = read_segment_csv(output_dir / "audio.csv")
    stored: list[dict[str, Any]] = []
    base_pts = video_run_start_pts if video_run_start_pts is not None else 0.0
    for path in sorted(output_dir.glob("audio-*.wav")):
        match = AUDIO_NAME_PATTERN.search(path.name)
        sequence = int(match.group(1)) if match else len(stored)
        relative_start, relative_end = ranges.get(path.name, (0.0, 0.0))
        try:
            with wave.open(str(path), "rb") as handle:
                sample_rate = handle.getframerate()
                channels = handle.getnchannels()
                sample_width = handle.getsampwidth()
                sample_count = handle.getnframes()
        except (wave.Error, EOFError) as exc:
            store.add_event(
                "AUDIO_SEGMENT_INVALID",
                {"path": str(path), "error": str(exc)},
                session_id,
                run_id,
            )
            continue
        duration = sample_count / sample_rate if sample_rate else 0.0
        if relative_end <= relative_start:
            relative_end = relative_start + duration
        expected_format = sample_rate == 16000 and channels == 1 and sample_width == 2
        status = "VERIFIED" if expected_format else "FORMAT_MISMATCH"
        detail_path = detail_dir / f"{path.stem}.wave.json"
        detail_path.write_text(
            json.dumps(
                {
                    "path": str(path),
                    "sample_rate": sample_rate,
                    "channels": channels,
                    "sample_width_bytes": sample_width,
                    "sample_count": sample_count,
                    "duration_s": duration,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        segment = SegmentRow(
            path=str(path),
            relative_start_s=relative_start,
            relative_end_s=relative_end,
            absolute_start_s=base_pts + relative_start,
            duration_s=duration,
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            status=status,
            sample_count=sample_count,
            sample_rate=sample_rate,
            channels=channels,
            detail_path=str(detail_path),
        )
        store.upsert_segment(session_id, run_id, "audio", sequence, segment)
        stored.append({**segment.__dict__, "sequence": sequence})
    return stored


def finalize_session(
    store: StateStore,
    session_id: str,
    detail_dir: Path,
) -> None:
    runs = store.list_runs(session_id)
    for run in runs:
        finalize_video_run(store, session_id, run, detail_dir)
    runs = store.list_runs(session_id)
    for run in runs:
        finalize_audio_run(
            store,
            session_id,
            run,
            detail_dir,
            float(run["media_start_pts"]) if run["media_start_pts"] is not None else None,
        )

    video_segments = store.list_segments(session_id, "video")
    if not video_segments:
        return
    origin = min(float(segment["absolute_start_s"]) for segment in video_segments)
    store.set_session_origin(session_id, origin)
    for segment in video_segments:
        start = float(segment["absolute_start_s"]) - origin
        end = start + float(segment["duration_s"])
        store.update_segment_session_offsets(str(segment["id"]), start, end)

    audio_segments = store.list_segments(session_id, "audio")
    video_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for segment in video_segments:
        video_by_run[str(segment["run_id"])].append(segment)
    for segment in audio_segments:
        run_video = video_by_run.get(str(segment["run_id"]), [])
        if not run_video:
            base_absolute = float(segment["absolute_start_s"])
        else:
            base_absolute = min(float(item["absolute_start_s"]) for item in run_video)
            base_absolute += float(segment["relative_start_s"])
        start = base_absolute - origin
        end = start + float(segment["duration_s"])
        store.update_segment_session_offsets(str(segment["id"]), start, end)

    store.clear_gaps(session_id)
    ordered = sorted(
        video_segments,
        key=lambda item: (float(item["absolute_start_s"]), int(item["sequence"])),
    )
    runs_by_id = {str(run["id"]): run for run in runs}
    for previous, current in zip(ordered, ordered[1:], strict=False):
        previous_end = float(previous["absolute_start_s"]) + float(previous["duration_s"])
        current_start = float(current["absolute_start_s"])
        gap_duration = current_start - previous_end
        if gap_duration <= 0.25:
            continue
        previous_run_id = str(previous["run_id"])
        current_run_id = str(current["run_id"])
        if previous_run_id != current_run_id:
            previous_reason = str(
                runs_by_id.get(previous_run_id, {}).get("reason") or "PREVIOUS_RUN_INTERRUPTED"
            )
            current_reason = str(
                runs_by_id.get(current_run_id, {}).get("reason") or "CURRENT_RUN_STARTED"
            )
            reason = f"{previous_reason}->{current_reason}"
        else:
            reason = "PTS_DISCONTINUITY"
        store.add_gap(
            session_id=session_id,
            previous_run_id=previous_run_id,
            next_run_id=current_run_id,
            previous_segment_id=str(previous["id"]),
            next_segment_id=str(current["id"]),
            start_session_s=previous_end - origin,
            end_session_s=current_start - origin,
            reason=reason,
            precision="measured_source_pts",
        )


def validate_recorded_session(store: StateStore, session_id: str) -> dict[str, Any]:
    video = store.list_segments(session_id, "video")
    audio = store.list_segments(session_id, "audio")
    gaps = store.list_gaps(session_id)
    audio_durations = [float(segment["duration_s"]) for segment in audio]
    regular_audio = audio_durations[:-1] if audio_durations else []
    tail_audio = audio_durations[-1] if audio_durations else None
    audio_regular_ok = all(
        abs(duration - AUDIO_SEGMENT_SECONDS) <= 0.2 for duration in regular_audio
    )
    audio_tail_ok = tail_audio is None or tail_audio < AUDIO_SEGMENT_SECONDS
    audio_format_ok = all(
        segment["sample_rate"] == 16000
        and segment["channels"] == 1
        and segment["status"] == "VERIFIED"
        for segment in audio
    )
    video_integrity_ok = all(
        segment["status"] == "VERIFIED" and bool(segment["keyframe_start"]) for segment in video
    )
    video_durations = [float(segment["duration_s"]) for segment in video]
    full_video = video_durations[:-1] if len(video_durations) > 1 else []
    segment_boundary_ok = all(
        abs(duration - VIDEO_SEGMENT_SECONDS) <= 2.2 for duration in full_video
    )
    monotonic = all(
        float(segment["session_start_s"]) <= float(segment["session_end_s"]) for segment in video
    )
    ordered_video = sorted(video, key=lambda segment: float(segment["absolute_start_s"]))
    overlaps = [
        max(
            0.0,
            (
                float(previous["absolute_start_s"])
                + float(previous["duration_s"])
                - float(current["absolute_start_s"])
            ),
        )
        for previous, current in zip(ordered_video, ordered_video[1:], strict=False)
    ]
    overlap_durations = [duration for duration in overlaps if duration > 0.05]
    return {
        "video_segment_count": len(video),
        "audio_segment_count": len(audio),
        "gap_count": len(gaps),
        "gap_durations_s": [float(gap["duration_s"]) for gap in gaps],
        "video_integrity_ok": video_integrity_ok,
        "video_keyframe_start_ok": all(bool(segment["keyframe_start"]) for segment in video),
        "video_segment_boundary_ok": segment_boundary_ok,
        "audio_format_ok": audio_format_ok,
        "audio_regular_30s_ok": audio_regular_ok,
        "audio_tail_lt_30s_ok": audio_tail_ok,
        "audio_tail_duration_s": tail_audio,
        "session_monotonic_ok": monotonic,
        "overlap_count": len(overlap_durations),
        "overlap_durations_s": overlap_durations,
        "video_durations_s": video_durations,
        "audio_durations_s": audio_durations,
    }
