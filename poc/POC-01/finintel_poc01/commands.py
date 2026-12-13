from __future__ import annotations

from pathlib import Path

from .models import ChannelSpec

VIDEO_SEGMENT_SECONDS = 60
AUDIO_SEGMENT_SECONDS = 30
SOURCE_SEGMENT_SECONDS = 2
SOURCE_DURATION_SECONDS = 360


def _http_input(source_url: str) -> list[str]:
    return [
        "-rw_timeout",
        "5000000",
        "-reconnect",
        "1",
        "-reconnect_streamed",
        "1",
        "-reconnect_delay_max",
        "2",
        "-reconnect_max_retries",
        "2",
        "-live_start_index",
        "-1",
        "-i",
        source_url,
    ]


def source_command(spec: ChannelSpec, source_dir: Path) -> list[str]:
    border_a = (
        "[0:v]"
        f"drawbox=x=0:y=0:w=640:h=48:color={spec.border_color}:t=fill,"
        f"drawbox=x=0:y=312:w=640:h=48:color={spec.border_color}:t=fill,"
        "format=yuv420p[v]"
    )
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        "-re",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=640x360:rate=30:duration={SOURCE_DURATION_SECONDS}",
        "-f",
        "lavfi",
        "-i",
        (
            f"sine=frequency={spec.frequency_hz}:sample_rate=48000:"
            f"duration={SOURCE_DURATION_SECONDS}"
        ),
        "-filter_complex",
        border_a,
        "-map",
        "[v]",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-g",
        "60",
        "-keyint_min",
        "60",
        "-sc_threshold",
        "0",
        "-pix_fmt",
        "yuv420p",
        "-b:v",
        "800k",
        "-maxrate",
        "800k",
        "-bufsize",
        "1600k",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-f",
        "hls",
        "-hls_time",
        str(SOURCE_SEGMENT_SECONDS),
        "-hls_list_size",
        "0",
        "-hls_flags",
        "independent_segments+temp_file",
        "-hls_segment_filename",
        str(source_dir / "segment-%05d.ts"),
        str(source_dir / "index.m3u8"),
    ]


def video_command(source_url: str, output_dir: Path, progress_path: Path) -> list[str]:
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
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-copyts",
        "-f",
        "segment",
        "-segment_time",
        str(VIDEO_SEGMENT_SECONDS),
        "-segment_time_delta",
        "0.05",
        "-segment_format",
        "matroska",
        "-segment_list",
        str(output_dir / "segments.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "+live",
        "-reset_timestamps",
        "0",
        "-break_non_keyframes",
        "0",
        str(output_dir / "video-%05d.mkv"),
    ]


def audio_command(source_url: str, output_dir: Path, progress_path: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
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
        str(AUDIO_SEGMENT_SECONDS),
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


def multi_output_block_command(source_url: str, output_dir: Path, tcp_url: str) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        *_http_input(source_url),
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        "-copyts",
        "-f",
        "segment",
        "-segment_time",
        "2",
        "-segment_time_delta",
        "0.05",
        "-segment_format",
        "matroska",
        "-segment_list",
        str(output_dir / "multi-video.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "+live",
        "-reset_timestamps",
        "0",
        str(output_dir / "multi-video-%05d.mkv"),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        tcp_url,
    ]


def audio_raw_block_command(source_url: str, tcp_url: str) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        *_http_input(source_url),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        tcp_url,
    ]


def playback_derivative_command(concat_list: Path, output_path: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "warning",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-avoid_negative_ts",
        "make_zero",
        str(output_path),
    ]


def ffprobe_json_command(path: Path) -> list[str]:
    return [
        "ffprobe",
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(path),
    ]


def ffprobe_video_packets_command(path: Path) -> list[str]:
    return [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_packets",
        "-show_entries",
        "packet=pts_time,dts_time,duration_time,flags",
        "-of",
        "json",
        str(path),
    ]


def decode_check_command(path: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0",
        "-f",
        "null",
        "-",
    ]


def recover_mkv_command(source_path: Path, recovered_path: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-v",
        "warning",
        "-fflags",
        "+genpts+discardcorrupt",
        "-err_detect",
        "ignore_err",
        "-i",
        str(source_path),
        "-map",
        "0",
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
        "-f",
        "matroska",
        str(recovered_path),
    ]
