from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .commands import SOURCE_DURATION_SECONDS, source_command
from .models import CHANNELS, ChannelSpec, utc_now
from .validation import sha256_file


class SourceFarm:
    def __init__(
        self,
        root: Path,
        base_url: str,
        source_duration_s: int = SOURCE_DURATION_SECONDS,
    ) -> None:
        self.root = root
        self.base_url = base_url.rstrip("/")
        self.source_duration_s = source_duration_s
        self.root.mkdir(parents=True, exist_ok=True)
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.log_handles: dict[str, Any] = {}

    def start(self, timeout_s: float = 30) -> None:
        for spec in CHANNELS:
            source_dir = self.root / spec.channel_id
            source_dir.mkdir(parents=True, exist_ok=True)
            log_handle = (source_dir / "publisher.stderr.log").open("ab", buffering=0)
            process = subprocess.Popen(
                source_command(spec, source_dir, self.source_duration_s),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=log_handle,
                start_new_session=True,
            )
            self.processes[spec.channel_id] = process
            self.log_handles[spec.channel_id] = log_handle
        deadline = time.monotonic() + timeout_s
        for spec in CHANNELS:
            playlist = self.root / spec.channel_id / "index.m3u8"
            while time.monotonic() < deadline:
                process = self.processes[spec.channel_id]
                if process.poll() is not None:
                    raise RuntimeError(
                        f"source publisher {spec.channel_id} exited with {process.returncode}"
                    )
                if (
                    playlist.exists()
                    and playlist.read_text(
                        encoding="utf-8",
                        errors="ignore",
                    ).count("#EXTINF")
                    >= 2
                ):
                    break
                time.sleep(0.2)
            else:
                raise TimeoutError(f"source playlist {spec.channel_id} did not become ready")

    def url(self, channel_id: str) -> str:
        return f"{self.base_url}/data/sources/{channel_id}/index.m3u8"

    def specs(self) -> tuple[ChannelSpec, ...]:
        return CHANNELS

    def fixture_manifest(self) -> dict[str, Any]:
        fixtures: list[dict[str, Any]] = []
        for spec in CHANNELS:
            playlist = self.root / spec.channel_id / "index.m3u8"
            segments = sorted((self.root / spec.channel_id).glob("segment-*.ts"))
            fixtures.append(
                {
                    "channel": spec.as_dict(),
                    "generator": {
                        "video": "testsrc2",
                        "audio": "sine",
                        "video_size": "640x360",
                        "video_rate": 30,
                        "video_codec": "libx264",
                        "video_bitrate": "800k",
                        "audio_codec": "aac",
                        "audio_bitrate": "96k",
                        "audio_sample_rate": 48000,
                        "gop_frames": 60,
                        "source_segment_s": 2,
                        "duration_s": self.source_duration_s,
                        "seed": None,
                        "deterministic_note": (
                            "lavfi testsrc2 has no seed option in FFmpeg 9.1; "
                            "channels are distinguished by border color and sine frequency."
                        ),
                    },
                    "playlist_path": str(playlist),
                    "playlist_sha256": sha256_file(playlist) if playlist.exists() else None,
                    "first_segments": [
                        {
                            "path": str(segment),
                            "size_bytes": segment.stat().st_size,
                            "sha256": sha256_file(segment),
                        }
                        for segment in segments[:3]
                    ],
                }
            )
        return {
            "captured_at": utc_now(),
            "fixtures": fixtures,
        }

    def stop(self) -> dict[str, int]:
        exit_codes: dict[str, int] = {}
        for channel_id, process in self.processes.items():
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            exit_codes[channel_id] = int(process.returncode)
            log_handle = self.log_handles.get(channel_id)
            if log_handle is not None:
                log_handle.close()
        return exit_codes


class BlockedTcpSink:
    """Accepts a TCP writer but deliberately never reads from the socket."""

    def __init__(self) -> None:
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = int(self.listener.getsockname()[1])
        self.client: socket.socket | None = None
        self.connected_event = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._accept,
            name="poc01-blocked-tcp-sink",
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        return f"tcp://127.0.0.1:{self.port}"

    def _accept(self) -> None:
        self.listener.settimeout(0.5)
        while not self._stop.is_set():
            try:
                client, _address = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            self.client = client
            self.connected_event.set()
            return

    def wait_connected(self, timeout_s: float) -> bool:
        return self.connected_event.wait(timeout_s)

    def wrote_bytes(self) -> int:
        if self.client is None:
            return 0
        try:
            return int(self.client.getsockopt(socket.SOL_SOCKET, socket.SO_RCVLOWAT))
        except OSError:
            return 0

    def close(self) -> None:
        self._stop.set()
        if self.client is not None:
            with contextlib.suppress(OSError):
                self.client.close()
        with contextlib.suppress(OSError):
            self.listener.close()
        self._thread.join(timeout=2)


def blocked_socket_traffic_note(sink: BlockedTcpSink) -> dict[str, Any]:
    return {
        "port": sink.port,
        "connected": sink.connected_event.is_set(),
        "reader_paused": True,
        "receive_buffer_bytes": 1024,
    }


class BlockedPipeSink:
    """Keeps a FIFO read descriptor open while deliberately never reading bytes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        os.mkfifo(self.path, 0o600)
        self.reader_fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)

    @property
    def output_url(self) -> str:
        return str(self.path)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self.reader_fd)
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)


def blocked_pipe_note(sink: BlockedPipeSink) -> dict[str, Any]:
    return {
        "path": str(sink.path),
        "reader_open": True,
        "reader_consumes_bytes": False,
    }


def fixture_hashes_manifest(path: Path) -> str:
    return json.dumps(
        json.loads(path.read_text(encoding="utf-8")),
        ensure_ascii=False,
        sort_keys=True,
    )
