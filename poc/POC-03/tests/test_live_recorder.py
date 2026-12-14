from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import SOCK_STREAM
from typing import Any, cast
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, Request, build_opener

import pytest
from finintel_poc03.live_recorder import (
    AUDIO_SEGMENT_SECONDS,
    SPOOL_SEGMENT_SECONDS,
    VIDEO_SEGMENT_SECONDS,
    MediaRelay,
    MediaSource,
    _open_pinned,
    _regular_audio_segments,
    _same_origin,
    _spool_six_second_boundaries,
    _validate_external_url,
    _ValidatedTarget,
    _video_segment_checks,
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
    last_cookie: str | None = None


class _HostCaptureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        server = cast(_HostCaptureServer, self.server)
        server.last_host = str(self.headers["Host"])
        server.last_cookie = self.headers.get("Cookie")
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


class _HlsHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        if self.path == "/master.m3u8":
            body = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nvariant.m3u8\n"
            content_type = "application/vnd.apple.mpegurl"
        elif self.path == "/variant.m3u8":
            body = (
                b"#EXTM3U\n"
                b'#EXT-X-MAP:URI="init.mp4"\n'
                b'#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
                b"#EXTINF:2.0,\n"
                b"segment-0.ts\n"
            )
            content_type = "application/vnd.apple.mpegurl"
        elif self.path == "/init.mp4":
            body = b"hls-init"
            content_type = "video/mp4"
        elif self.path == "/key.bin":
            body = b"0123456789abcdef"
            content_type = "application/octet-stream"
        elif self.path == "/segment-0.ts":
            body = b"hls-segment"
            content_type = "video/mp2t"
        else:
            self.send_error(404)
            return
        status = 200
        range_header = self.headers.get("Range")
        if self.path == "/segment-0.ts" and range_header == "bytes=0-4":
            body = body[:5]
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", "bytes 0-4/11")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


class _LiveHlsServer(ThreadingHTTPServer):
    playlist_requests = 0


class _LiveHlsHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        server = cast(_LiveHlsServer, self.server)
        if self.path == "/master.m3u8":
            body = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlive.m3u8\n"
            content_type = "application/vnd.apple.mpegurl"
        elif self.path == "/live.m3u8":
            server.playlist_requests += 1
            current = f"segment-{server.playlist_requests - 1}.ts"
            previous = (
                f"segment-{server.playlist_requests - 2}.ts\n"
                if server.playlist_requests > 1
                else ""
            )
            body = f"#EXTM3U\n{previous}#EXTINF:2.0,\n{current}\n".encode()
            content_type = "application/vnd.apple.mpegurl"
        elif self.path.startswith("/segment-"):
            body = self.path.encode()
            content_type = "video/mp2t"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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


def test_short_recording_accepts_one_complete_video_segment() -> None:
    checks = _video_segment_checks(
        [{"duration_s": 58.616}],
        duration_s=60,
    )

    assert checks == {
        "video_segments_present": True,
        "video_stream_copy_60s_boundaries": True,
    }


def test_multi_segment_recording_requires_regular_full_boundaries() -> None:
    regular = _video_segment_checks(
        [{"duration_s": 60.01}, {"duration_s": 59.99}, {"duration_s": 4.2}],
        duration_s=125,
    )
    missing_split = _video_segment_checks(
        [{"duration_s": 118.5}],
        duration_s=120,
    )

    assert regular["video_stream_copy_60s_boundaries"] is True
    assert missing_split["video_stream_copy_60s_boundaries"] is False


def test_spool_boundaries_allow_keyframe_jitter_without_accepting_long_chunks() -> None:
    observed = [
        {"duration_s": 6.4963},
        {"duration_s": 6.5763},
        {"duration_s": 6.5923},
        {"duration_s": 6.6113},
        {"duration_s": 4.4183},
        {"duration_s": 4.4343},
    ]
    too_long = [
        {"duration_s": 7.2},
        {"duration_s": 4.4},
    ]

    assert _spool_six_second_boundaries(observed) is True
    assert _spool_six_second_boundaries(too_long) is False


def test_regular_audio_segments_allow_sample_boundary_jitter() -> None:
    observed = [
        {"duration_s": 31.1893125},
        {"duration_s": 30.1653125},
    ]
    too_long = [
        {"duration_s": 32.2},
        {"duration_s": 29.0},
    ]

    assert _regular_audio_segments(observed) is True
    assert _regular_audio_segments(too_long) is False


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


def test_media_relay_fails_over_to_alternate_source_candidate(
    media_server: tuple[ThreadingHTTPServer, str],
) -> None:
    _server, working_url = media_server
    source = MediaSource(
        remote_url="http://127.0.0.1:1/unreachable.flv",
        referer="http://127.0.0.1/referer",
        alternate_urls=(working_url,),
    )
    with MediaRelay(source, allow_private_targets_for_test=True) as relay:
        response = build_opener(ProxyHandler({})).open(relay.local_url, timeout=10)
        body = response.read()
        response.close()
        evidence = relay.evidence()

    assert body == b"x" * 320_000
    assert evidence["source_candidate_count"] == 2
    assert evidence["active_source_ordinal"] == 1
    assert evidence["remote_requests"] == 2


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


def test_private_media_headers_are_used_but_redacted() -> None:
    source = MediaSource(
        remote_url="https://media.example/live.flv",
        referer="https://live.douyin.com/1",
        private_headers=(("Cookie", "ttwid=secret"),),
    )

    assert source.remote_headers()["Cookie"] == "ttwid=secret"
    assert "ttwid=secret" not in repr(source)
    assert not _same_origin(
        "https://live.douyin.com/1",
        "https://pull-flv.example/live.flv",
    )


def test_media_validation_allows_explicit_platform_http_but_keeps_public_address_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "finintel_poc03.live_recorder.socket.getaddrinfo",
        lambda *_args, **_kwargs: [
            (2, SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
        ],
    )
    target = _validate_external_url(
        "http://platform-media.example/live.flv",
        allow_private_targets_for_test=False,
        allow_http=True,
    )
    assert target.scheme == "http"

    with pytest.raises(ValueError, match="HTTPS"):
        _validate_external_url(
            "http://platform-media.example/live.flv",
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


def test_media_relay_does_not_forward_cookie_to_cross_origin_hls_resource() -> None:
    source_server = _HostCaptureServer(("127.0.0.1", 0), _HostCaptureHandler)
    child_server = _HostCaptureServer(("127.0.0.1", 0), _HostCaptureHandler)
    source_thread = threading.Thread(target=source_server.serve_forever, daemon=True)
    child_thread = threading.Thread(target=child_server.serve_forever, daemon=True)
    source_thread.start()
    child_thread.start()
    try:
        source_port = int(source_server.server_address[1])
        child_port = int(child_server.server_address[1])
        source = MediaSource(
            remote_url=f"http://127.0.0.1:{source_port}/master.m3u8",
            referer="https://live.example/room",
            private_headers=(("Cookie", "session=secret"),),
        )
        with MediaRelay(source, allow_private_targets_for_test=True) as relay:
            source_response = relay._open_remote()
            try:
                assert source_response.read() == b"pinned"
            finally:
                source_response.close()
            response = relay._open_remote(f"http://127.0.0.1:{child_port}/segment.ts")
            try:
                assert response.read() == b"pinned"
            finally:
                response.close()
        assert source_server.last_cookie == "session=secret"
        assert child_server.last_cookie is None
    finally:
        source_server.shutdown()
        child_server.shutdown()
        source_server.server_close()
        child_server.server_close()
        source_thread.join(timeout=5)
        child_thread.join(timeout=5)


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


def test_hls_relay_rewrites_nested_playlist_and_segment_to_loopback() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HlsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        remote_url = f"http://127.0.0.1:{port}/master.m3u8"
        with MediaRelay(
            MediaSource(remote_url=remote_url, referer="https://live.example/room"),
            allow_private_targets_for_test=True,
        ) as relay:
            opener = build_opener(ProxyHandler({}))
            master_response = opener.open(relay.local_url, timeout=10)
            master = master_response.read().decode()
            master_response.close()
            variant_path = next(
                line for line in master.splitlines() if line and not line.startswith("#")
            )
            variant_response = opener.open(
                urljoin(relay.local_url, variant_path),
                timeout=10,
            )
            variant = variant_response.read().decode()
            variant_response.close()
            uri_paths = re.findall(r'URI="([^"]+)"', variant)
            init_path, key_path = uri_paths
            segment_path = next(
                line for line in variant.splitlines() if line and not line.startswith("#")
            )
            init_response = opener.open(urljoin(relay.local_url, init_path), timeout=10)
            assert init_response.read() == b"hls-init"
            init_response.close()
            key_response = opener.open(urljoin(relay.local_url, key_path), timeout=10)
            assert key_response.read() == b"0123456789abcdef"
            key_response.close()
            segment_response = opener.open(
                Request(
                    urljoin(relay.local_url, segment_path),
                    headers={"Range": "bytes=0-4"},
                ),
                timeout=10,
            )
            assert segment_response.status == 206
            assert segment_response.headers["Content-Range"] == "bytes 0-4/11"
            assert segment_response.read() == b"hls-s"
            segment_response.close()
            evidence = relay.evidence()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert evidence["relay_mode"] == "HLS"
    assert evidence["hls_playlist_requests"] == 2
    assert evidence["hls_segment_requests"] == 3
    assert evidence["remote_requests"] == 5
    assert evidence["single_upstream_ok"] is True
    assert evidence["remote_media_url_logged"] is False


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_ffmpeg_records_fmp4_hls_through_loopback_relay(tmp_path: Path) -> None:
    playlist = tmp_path / "index.m3u8"
    recording = tmp_path / "recording.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "24",
            "-c:a",
            "aac",
            "-f",
            "hls",
            "-hls_time",
            "1",
            "-hls_list_size",
            "0",
            "-hls_segment_type",
            "fmp4",
            str(playlist),
        ],
        check=True,
        timeout=30,
    )
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        partial(SimpleHTTPRequestHandler, directory=str(tmp_path)),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        source = MediaSource(
            remote_url=f"http://127.0.0.1:{port}/index.m3u8",
            referer="https://live.example/room",
        )
        with MediaRelay(source, allow_private_targets_for_test=True) as relay:
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    relay.local_url,
                    "-c",
                    "copy",
                    str(recording),
                ],
                check=True,
                timeout=30,
            )
            evidence = relay.evidence()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "json",
            str(recording),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    streams = cast(dict[str, Any], json.loads(probe.stdout)).get("streams", [])
    codecs = {item.get("codec_name") for item in cast(list[dict[str, Any]], streams)}
    assert {"h264", "aac"}.issubset(codecs)
    assert evidence["relay_mode"] == "HLS"
    assert evidence["hls_playlist_requests"] >= 1
    assert evidence["hls_segment_requests"] >= 2
    assert evidence["remote_media_url_logged"] is False


def test_hls_live_playlist_refresh_exposes_new_segment() -> None:
    server = _LiveHlsServer(("127.0.0.1", 0), _LiveHlsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        source = MediaSource(
            remote_url=f"http://127.0.0.1:{port}/master.m3u8",
            referer="https://live.example/room",
        )
        with MediaRelay(source, allow_private_targets_for_test=True) as relay:
            opener = build_opener(ProxyHandler({}))
            master_response = opener.open(relay.local_url, timeout=10)
            master = master_response.read().decode()
            master_response.close()
            variant_path = next(
                line for line in master.splitlines() if line and not line.startswith("#")
            )
            variant_url = urljoin(relay.local_url, variant_path)
            first_response = opener.open(variant_url, timeout=10)
            first_playlist = first_response.read().decode()
            first_response.close()
            second_response = opener.open(variant_url, timeout=10)
            second_playlist = second_response.read().decode()
            second_response.close()
            first_segment = next(
                line for line in first_playlist.splitlines() if line and not line.startswith("#")
            )
            second_segments = [
                line for line in second_playlist.splitlines() if line and not line.startswith("#")
            ]
            assert len(second_segments) == 2
            first_segment_response = opener.open(
                urljoin(relay.local_url, first_segment),
                timeout=10,
            )
            assert first_segment_response.read() == b"/segment-0.ts"
            first_segment_response.close()
            new_segment_response = opener.open(
                urljoin(relay.local_url, second_segments[1]),
                timeout=10,
            )
            assert new_segment_response.read() == b"/segment-1.ts"
            new_segment_response.close()
            evidence = relay.evidence()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert server.playlist_requests == 2
    assert evidence["hls_playlist_requests"] == 3
    assert evidence["hls_segment_requests"] == 2
    assert evidence["remote_requests"] == 5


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
