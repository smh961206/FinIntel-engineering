#!/usr/bin/env python3
"""Offline Chromium/FFmpeg media compatibility smoke for the Collector image."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


def run_ffmpeg(*arguments: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", *arguments],
        check=True,
        timeout=60,
    )


def probe(path: Path) -> dict[str, object]:
    completed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    value = json.loads(completed.stdout)
    if not isinstance(value, dict):
        raise TypeError("ffprobe JSON 根节点不是对象")
    return value


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="finintel-media-") as temporary:
        root = Path(temporary)
        source = root / "source.mp4"
        playlist = root / "playlist.m3u8"
        recording = root / "recording.mkv"
        audio = root / "audio.wav"

        run_ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "24",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(source),
        )
        run_ffmpeg(
            "-i",
            str(source),
            "-c",
            "copy",
            "-f",
            "hls",
            "-hls_time",
            "1",
            "-hls_list_size",
            "0",
            str(playlist),
        )
        run_ffmpeg(
            "-i",
            str(playlist),
            "-c",
            "copy",
            "-f",
            "matroska",
            str(recording),
        )
        run_ffmpeg(
            "-i",
            str(playlist),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio),
        )

        source_streams = probe(source).get("streams", [])
        recording_streams = probe(recording).get("streams", [])
        audio_streams = probe(audio).get("streams", [])
        if not isinstance(source_streams, list) or not isinstance(recording_streams, list):
            raise TypeError("ffprobe streams 字段无效")
        if not isinstance(audio_streams, list) or not audio_streams:
            raise TypeError("PCM WAV 没有音频流")

        codecs = {
            str(stream.get("codec_name"))
            for stream in source_streams
            if isinstance(stream, dict)
        }
        if not {"h264", "aac"}.issubset(codecs):
            raise AssertionError(f"源 MP4 缺少 H.264/AAC: {codecs}")
        if len(recording_streams) < 2:
            raise AssertionError("HLS 转 MKV 后缺少视频或音频流")
        audio_stream = audio_streams[0]
        if not isinstance(audio_stream, dict):
            raise TypeError("PCM WAV stream 不是对象")
        if audio_stream.get("sample_rate") != "16000" or audio_stream.get("channels") != 1:
            raise AssertionError(f"PCM WAV 参数错误: {audio_stream}")

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            lambda *args, **kwargs: SimpleHTTPRequestHandler(  # type: ignore[arg-type]
                *args,
                directory=str(root),
                **kwargs,
            ),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True,
                    args=["--autoplay-policy=no-user-gesture-required"],
                )
                page = browser.new_page()
                page.set_content(
                    f"""
                    <video id="video" muted playsinline controls>
                      <source src="http://127.0.0.1:{server.server_port}/source.mp4"
                              type="video/mp4">
                    </video>
                    """
                )
                page.wait_for_function(
                    "document.querySelector('video').readyState >= 2",
                    timeout=15_000,
                )
                page.evaluate("document.querySelector('video').play()")
                page.wait_for_function(
                    "document.querySelector('video').currentTime > 0.5",
                    timeout=10_000,
                )
                page.evaluate(
                    "() => { const v = document.querySelector('video'); v.currentTime = 2; }"
                )
                page.wait_for_function(
                    "document.querySelector('video').currentTime >= 1.95",
                    timeout=10_000,
                )
                can_play = page.evaluate(
                    "document.querySelector('video').canPlayType('video/mp4; codecs=\"avc1.42E01E, mp4a.40.2\"')"
                )
                browser_version = browser.version
                browser.close()
        finally:
            server.shutdown()
            thread.join(timeout=5)

        print(
            json.dumps(
                {
                    "browser": browser_version,
                    "source_codecs": sorted(codecs),
                    "recording_streams": len(recording_streams),
                    "audio": {
                        "sample_rate": audio_stream["sample_rate"],
                        "channels": audio_stream["channels"],
                        "codec": audio_stream["codec_name"],
                    },
                    "can_play_mp4": can_play,
                    "seek_seconds": 2,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
