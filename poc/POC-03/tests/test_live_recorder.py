from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import SOCK_STREAM
from typing import cast
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

import pytest
from finintel_poc03.live_recorder import (
    AUDIO_SEGMENT_SECONDS,
    SPOOL_SEGMENT_SECONDS,
    VIDEO_SEGMENT_SECONDS,
    MediaRelay,
    MediaSource,
    _open_pinned,
    _validate_external_url,
    _ValidatedTarget,
    audio_from_spool_command,
    recording_command,
    segment_mkv_command,
)


class _MediaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        body = b"x" * 320_000
        self.send_response(200)
        self.send_header("Content-Type", "video/x-flv")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _HostCaptureServer(ThreadingHTTPServer):
    last_host: str = ""


class _HostCaptureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        cast(_HostCaptureServer, self.server).last_host = str(self.headers["Host"])
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"pinned")

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _BlockingMediaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    release = threading.Event()

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "video/x-flv")
        self.end_headers()
        self.wfile.flush()
        self.release.wait(timeout=5)
        self.wfile.write(b"stream")

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def media_server() -> Iterator[tuple[ThreadingHTTPServer, str]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MediaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        yield server, f"http://127.0.0.1:{port}/live.flv"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_recording_command_has_one_loopback_input_and_both_local_outputs(
    tmp_path: Path,
) -> None:
    command = recording_command(
        "http://127.0.0.1:9123/opaque.flv",
        recording_dir=tmp_path / "video",
        spool_dir=tmp_path / "spool",
        progress_path=tmp_path / "progress.txt",
        duration_s=180,
    )
    assert command.count("-i") == 1
    assert command[command.index("-i") + 1] == "http://127.0.0.1:9123/opaque.flv"
    assert command.count("http://127.0.0.1:9123/opaque.flv") == 1
    assert "-reconnect" not in command
    assert command[command.index("-c") + 1] == "copy"
    assert str(SPOOL_SEGMENT_SECONDS) in command
    assert any(item.endswith("capture.mkv") for item in command)
    assert any(item.endswith("spool-%05d.ts") for item in command)
    assert "-t" not in command

    segment_command = segment_mkv_command(tmp_path / "video" / "capture.mkv", tmp_path / "video")
    assert segment_command[segment_command.index("-c") + 1] == "copy"
    assert segment_command[segment_command.index("-segment_time") + 1] == str(VIDEO_SEGMENT_SECONDS)
    assert segment_command[segment_command.index("-reset_timestamps") + 1] == "1"
    assert "-copyts" not in segment_command
    assert any(item.endswith("video-%05d.mkv") for item in segment_command)


def test_recording_duration_is_bounded(tmp_path: Path) -> None:
    accepted = recording_command(
        "http://127.0.0.1:9123/opaque.flv",
        recording_dir=tmp_path / "video-900",
        spool_dir=tmp_path / "spool-900",
        progress_path=tmp_path / "progress-900.txt",
        duration_s=900,
    )
    assert accepted[accepted.index("-i") + 1] == "http://127.0.0.1:9123/opaque.flv"
    with pytest.raises(ValueError, match="duration must be 1"):
        recording_command(
            "http://127.0.0.1:9123/opaque.flv",
            recording_dir=tmp_path / "video",
            spool_dir=tmp_path / "spool",
            progress_path=tmp_path / "progress.txt",
            duration_s=0,
        )
    with pytest.raises(ValueError, match="duration must be 1"):
        recording_command(
            "http://127.0.0.1:9123/opaque.flv",
            recording_dir=tmp_path / "video",
            spool_dir=tmp_path / "spool",
            progress_path=tmp_path / "progress.txt",
            duration_s=901,
        )


def test_audio_worker_uses_local_spool_and_16khz_mono_pcm16(tmp_path: Path) -> None:
    command = audio_from_spool_command(
        tmp_path / "concat.txt",
        tmp_path / "audio.wav",
    )
    assert command[command.index("-f") + 1] == "concat"
    assert command[command.index("-ar") + 1] == "16000"
    assert command[command.index("-ac") + 1] == "1"
    assert command[command.index("-c:a") + 1] == "pcm_s16le"
    assert str(AUDIO_SEGMENT_SECONDS) not in command
    assert not any(item.startswith("http://") or item.startswith("https://") for item in command)


def test_relay_uses_one_loopback_connection_and_counts_remote_bytes(
    media_server: tuple[ThreadingHTTPServer, str],
) -> None:
    _server, remote_url = media_server
    with MediaRelay(
        MediaSource(remote_url=remote_url, referer="http://127.0.0.1/referer"),
        allow_private_targets_for_test=True,
    ) as relay:
        response = build_opener(ProxyHandler({})).open(relay.local_url, timeout=10)
        body = response.read()
        response.close()
        evidence = relay.evidence()
    assert body == b"x" * 320_000
    assert evidence["accepted_loopback_connections"] == 1
    assert evidence["completed_loopback_connections"] == 1
    assert evidence["max_concurrent_loopback_connections"] == 1
    assert evidence["sequential_reconnects"] == 0
    assert evidence["remote_requests"] == 1
    assert evidence["bytes_transmitted"] == 320_000
    assert evidence["single_upstream_ok"] is True
    assert evidence["request_limits"] is None
    assert evidence["host_allowlist"] is None


def test_media_validation_rejects_private_targets_without_host_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "finintel_poc03.live_recorder.socket.getaddrinfo",
        lambda *_args, **_kwargs: [
            (2, SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ],
    )
    _validate_external_url(
        "https://new-unlisted-cdn.example/live.flv",
        allow_private_targets_for_test=False,
    )

    monkeypatch.setattr(
        "finintel_poc03.live_recorder.socket.getaddrinfo",
        lambda *_args, **_kwargs: [
            (2, SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ],
    )
    with pytest.raises(ValueError, match="non-public"):
        _validate_external_url(
            "https://private-cdn.example/live.flv",
            allow_private_targets_for_test=False,
        )


def test_http_connection_uses_validated_ip_without_host_allowlist() -> None:
    server = _HostCaptureServer(("127.0.0.1", 0), _HostCaptureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        target = _ValidatedTarget(
            scheme="http",
            host="unlisted-rotating-cdn.example",
            port=port,
            address="127.0.0.1",
            request_target="/live.flv",
            host_header=f"unlisted-rotating-cdn.example:{port}",
        )
        response = _open_pinned(
            target,
            headers={"User-Agent": "fixture"},
        )
        try:
            assert response.status == 200
            assert response.read() == b"pinned"
        finally:
            response.close()
        assert server.last_host == f"unlisted-rotating-cdn.example:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_relay_allows_sequential_reconnect_on_one_logical_source(
    media_server: tuple[ThreadingHTTPServer, str],
) -> None:
    _server, remote_url = media_server
    with MediaRelay(
        MediaSource(remote_url=remote_url, referer="http://127.0.0.1/referer"),
        allow_private_targets_for_test=True,
    ) as relay:
        for _ in range(2):
            response = build_opener(ProxyHandler({})).open(relay.local_url, timeout=10)
            assert response.read() == b"x" * 320_000
            response.close()
        evidence = relay.evidence()
    assert evidence["accepted_loopback_connections"] == 2
    assert evidence["completed_loopback_connections"] == 2
    assert evidence["max_concurrent_loopback_connections"] == 1
    assert evidence["sequential_reconnects"] == 1
    assert evidence["single_upstream_ok"] is True
    assert evidence["error_type"] is None


def test_relay_rejects_concurrent_upstream_consumers() -> None:
    _BlockingMediaHandler.release.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BlockingMediaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        remote_url = f"http://127.0.0.1:{port}/live.flv"
        with MediaRelay(
            MediaSource(remote_url=remote_url, referer="http://127.0.0.1/referer"),
            allow_private_targets_for_test=True,
        ) as relay:
            first = build_opener(ProxyHandler({})).open(relay.local_url, timeout=10)
            try:
                with pytest.raises(HTTPError) as exc_info:
                    build_opener(ProxyHandler({})).open(relay.local_url, timeout=2)
                assert exc_info.value.code == 429
            finally:
                _BlockingMediaHandler.release.set()
                assert first.read() == b"stream"
                first.close()
        evidence = relay.evidence()
    finally:
        _BlockingMediaHandler.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert evidence["accepted_loopback_connections"] == 2
    assert evidence["max_concurrent_loopback_connections"] == 1
    assert evidence["single_upstream_ok"] is False
    assert evidence["error_type"] == "CONCURRENT_UPSTREAM_VIOLATION"


def test_relay_does_not_log_signed_query(
    media_server: tuple[ThreadingHTTPServer, str],
) -> None:
    _server, remote_url = media_server
    source = MediaSource(
        remote_url=f"{remote_url}?token=do-not-persist",
        referer="http://127.0.0.1/referer",
    )
    with MediaRelay(source, allow_private_targets_for_test=True) as relay:
        response = build_opener(ProxyHandler({})).open(relay.local_url, timeout=10)
        response.read()
        response.close()
        evidence = relay.evidence()
    serialized = str(evidence)
    assert "do-not-persist" not in serialized
    assert "token=" not in serialized
    assert evidence["request_limits"] is None
    assert evidence["host_allowlist"] is None
