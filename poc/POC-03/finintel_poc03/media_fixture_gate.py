from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from .live_recorder import LiveRecordingRun, MediaSource, run_live_recording


class _FixtureServer(ThreadingHTTPServer):
    media_path: Path


class _FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        server = cast(_FixtureServer, self.server)
        body = server.media_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "video/x-flv")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def _run(command: list[str], *, timeout_s: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
    )


def _generate_fixture(path: Path) -> subprocess.CompletedProcess[str]:
    return _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-loglevel",
            "warning",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=72",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=72",
            "-map",
            "0:v:0",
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
            "500k",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-f",
            "flv",
            str(path),
        ]
    )


def run(output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="poc03-media-gate-") as temporary:
        temporary_root = Path(temporary)
        fixture_path = temporary_root / "fixture.flv"
        generation = _generate_fixture(fixture_path)
        (output_dir / "fixture-generation.log").write_text(
            generation.stdout + generation.stderr,
            encoding="utf-8",
        )
        if generation.returncode != 0 or not fixture_path.is_file():
            raise RuntimeError("synthetic FLV fixture generation failed")
        server = _FixtureServer(("127.0.0.1", 0), _FixtureHandler)
        server.media_path = fixture_path
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = int(server.server_address[1])
            result_path = run_live_recording(
                LiveRecordingRun(
                    source=MediaSource(
                        remote_url=f"http://127.0.0.1:{port}/fixture.flv",
                        referer="http://127.0.0.1/fixture",
                    ),
                    output_dir=output_dir,
                    media_dir=temporary_root / "media",
                    approval_reference="offline-synthetic-media-gate",
                    duration_s=65,
                    allow_private_media_for_test=True,
                )
            )
            result = cast(dict[str, Any], json.loads(result_path.read_text(encoding="utf-8")))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    result["synthetic_fixture"] = True
    result["real_platform_access"] = False
    result["fixture_generation_exit_code"] = generation.returncode
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 bounded media pipeline fixture gate")
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = run(args.output)
    (args.output / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"{result['status']}: synthetic bounded media pipeline")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
