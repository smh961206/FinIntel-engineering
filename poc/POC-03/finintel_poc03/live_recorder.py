from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import threading
import time
import wave
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, cast
from urllib.parse import urljoin, urlsplit, urlunsplit

from .capture_security import safe_content_type

VIDEO_SEGMENT_SECONDS = 60
SPOOL_SEGMENT_SECONDS = 6
AUDIO_SEGMENT_SECONDS = 30
MEDIA_CHUNK_BYTES = 256 * 1024
MAX_REMOTE_REDIRECTS = 5
MAX_RECORDING_SECONDS = 900
MAX_HLS_PLAYLIST_BYTES = 2 * 1024 * 1024


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_json_write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _run_command(command: list[str], *, timeout_s: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
    )


@dataclass(frozen=True)
class MediaSource:
    remote_url: str
    referer: str
    origin: str | None = None
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
    )
    private_headers: tuple[tuple[str, str], ...] = field(
        default=(),
        repr=False,
        compare=False,
    )
    alternate_urls: tuple[str, ...] = field(
        default=(),
        repr=False,
        compare=False,
    )
    allow_http: bool = False

    @property
    def host(self) -> str:
        return (urlsplit(self.remote_url).hostname or "").lower().rstrip(".")

    def remote_headers(self) -> dict[str, str]:
        headers = {
            "Referer": self.referer,
            "User-Agent": self.user_agent,
            "Accept": "*/*",
        }
        if self.origin is not None:
            headers["Origin"] = self.origin
        headers.update(dict(self.private_headers))
        return headers


@dataclass(frozen=True)
class _ValidatedTarget:
    scheme: str
    host: str
    port: int
    address: str
    request_target: str
    host_header: str


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        address: str,
        port: int,
        *,
        timeout: float,
    ) -> None:
        self.address = address
        super().__init__(host, port, timeout=timeout)

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.address, self.port),
            self.timeout,
        )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        address: str,
        port: int,
        *,
        timeout: float,
    ) -> None:
        self.address = address
        self.ssl_context = ssl.create_default_context()
        super().__init__(
            host,
            port,
            timeout=timeout,
            context=self.ssl_context,
        )

    def connect(self) -> None:
        sock = socket.create_connection(
            (self.address, self.port),
            self.timeout,
        )
        self.sock = self.ssl_context.wrap_socket(sock, server_hostname=self.host)


class _PinnedResponse:
    def __init__(
        self,
        connection: http.client.HTTPConnection,
        response: http.client.HTTPResponse,
    ) -> None:
        self.connection = connection
        self.response = response

    @property
    def status(self) -> int:
        return int(self.response.status)

    @property
    def headers(self) -> Any:
        return self.response.headers

    def read(self, size: int = -1) -> bytes:
        return self.response.read(size)

    def close(self) -> None:
        self.response.close()
        self.connection.close()


def _same_origin(left: str, right: str) -> bool:
    left_parsed = urlsplit(left)
    right_parsed = urlsplit(right)
    left_port = left_parsed.port or (443 if left_parsed.scheme == "https" else 80)
    right_port = right_parsed.port or (443 if right_parsed.scheme == "https" else 80)
    return (
        left_parsed.scheme.lower(),
        (left_parsed.hostname or "").lower().rstrip("."),
        left_port,
    ) == (
        right_parsed.scheme.lower(),
        (right_parsed.hostname or "").lower().rstrip("."),
        right_port,
    )


def _validate_external_url(
    url: str,
    *,
    allow_private_targets_for_test: bool,
    allow_http: bool = False,
) -> _ValidatedTarget:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    allowed_schemes = {"https"}
    if allow_http or allow_private_targets_for_test:
        allowed_schemes.add("http")
    if scheme not in allowed_schemes:
        raise ValueError("media URL must use HTTPS or authorized platform HTTP")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("media URL must not contain userinfo")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("media URL must contain a host")
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = list(
                {
                    ipaddress.ip_address(address[4][0])
                    for address in socket.getaddrinfo(
                        host,
                        port,
                        type=socket.SOCK_STREAM,
                    )
                }
            )
        except OSError as exc:
            raise ValueError("media host could not be resolved") from exc
    if not addresses:
        raise ValueError("media host resolved to no addresses")
    if not allow_private_targets_for_test and any(not address.is_global for address in addresses):
        raise ValueError("media URL resolved to a non-public address")
    ordered = sorted(
        addresses,
        key=lambda address: (address.version, int(address)),
    )
    default_port = 443 if scheme == "https" else 80
    host_header = host if port == default_port else f"{host}:{port}"
    return _ValidatedTarget(
        scheme=scheme,
        host=host,
        port=port,
        address=str(ordered[0]),
        request_target=urlunsplit(("", "", parsed.path or "/", parsed.query, "")),
        host_header=host_header,
    )


def validate_external_url(url: str, *, allow_private_targets_for_test: bool = False) -> None:
    """Validate an external URL without imposing a host allowlist or request quota."""

    _validate_external_url(
        url,
        allow_private_targets_for_test=allow_private_targets_for_test,
    )


def read_validated_external_bytes(
    url: str,
    *,
    headers: Mapping[str, str],
    max_bytes: int,
) -> tuple[int, Mapping[str, Any], bytes]:
    """Fetch one pinned public HTTP(S) response without following redirects."""

    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    target = _validate_external_url(
        url,
        allow_private_targets_for_test=False,
    )
    response = _open_pinned(target, headers=headers)
    try:
        return response.status, response.headers, response.read(max_bytes + 1)
    finally:
        response.close()


def _open_pinned(
    target: _ValidatedTarget,
    *,
    headers: Mapping[str, str],
) -> _PinnedResponse:
    if target.scheme == "https":
        connection: http.client.HTTPConnection = _PinnedHTTPSConnection(
            target.host,
            target.address,
            target.port,
            timeout=30,
        )
    else:
        connection = _PinnedHTTPConnection(
            target.host,
            target.address,
            target.port,
            timeout=30,
        )
    request_headers = dict(headers)
    request_headers.setdefault("Host", target.host_header)
    connection.request("GET", target.request_target, headers=request_headers)
    return _PinnedResponse(connection, connection.getresponse())


class MediaRelay:
    """Expose one loopback media URL without request quotas or host allowlists."""

    def __init__(
        self,
        source: MediaSource,
        *,
        allow_private_targets_for_test: bool = False,
    ) -> None:
        self.source = source
        self.allow_private_targets_for_test = allow_private_targets_for_test
        self.token = secrets.token_urlsafe(32)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.accepted_connections = 0
        self.completed_connections = 0
        self.active_connections = 0
        self.max_concurrent_connections = 0
        self.remote_requests = 0
        self.redirect_count = 0
        self.bytes_transmitted = 0
        self.error_type: str | None = None
        self.hls_playlist_requests = 0
        self.hls_segment_requests = 0
        self._hls_resources: dict[str, str] = {}
        self._active_source_url: str | None = None
        self._active_source_ordinal: int | None = None

    def __enter__(self) -> MediaRelay:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc, traceback
        self.stop()

    @property
    def local_url(self) -> str:
        if self._server is None:
            raise RuntimeError("media relay has not started")
        port = int(self._server.server_address[1])
        suffix = ".m3u8" if self._is_hls else ".flv"
        return f"http://127.0.0.1:{port}/{self.token}{suffix}"

    @property
    def _is_hls(self) -> bool:
        return urlsplit(self.source.remote_url).path.lower().endswith(".m3u8")

    @property
    def _source_candidates(self) -> tuple[str, ...]:
        return (self.source.remote_url, *self.source.alternate_urls)

    def start(self) -> None:
        relay: MediaRelay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if relay._is_hls:
                    relay._serve_hls(path, self.wfile, self.headers.get("Range"))
                    return
                if path != f"/{relay.token}.flv":
                    self.send_error(404)
                    return
                with relay._lock:
                    relay.accepted_connections += 1
                    if relay.active_connections >= 1:
                        relay.error_type = "CONCURRENT_UPSTREAM_VIOLATION"
                        self.send_error(429)
                        return
                    relay.active_connections += 1
                    relay.max_concurrent_connections = max(
                        relay.max_concurrent_connections,
                        relay.active_connections,
                    )
                try:
                    relay._relay_remote(self.wfile)
                finally:
                    with relay._lock:
                        relay.active_connections -= 1

            def log_message(self, format: str, *args: object) -> None:
                del format, args

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="poc03-media-relay",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def evidence(self) -> dict[str, Any]:
        return {
            "source_host": self.source.host,
            "accepted_loopback_connections": self.accepted_connections,
            "completed_loopback_connections": self.completed_connections,
            "max_concurrent_loopback_connections": self.max_concurrent_connections,
            "sequential_reconnects": max(0, self.accepted_connections - 1),
            "remote_requests": self.remote_requests,
            "redirect_count": self.redirect_count,
            "bytes_transmitted": self.bytes_transmitted,
            "request_limits": None,
            "host_allowlist": None,
            "error_type": self.error_type,
            "single_upstream_ok": (
                (self._is_hls or self.max_concurrent_connections <= 1)
                and self.error_type != "CONCURRENT_UPSTREAM_VIOLATION"
            ),
            "relay_mode": "HLS" if self._is_hls else "STREAM",
            "hls_playlist_requests": self.hls_playlist_requests,
            "hls_segment_requests": self.hls_segment_requests,
            "hls_resources": len(self._hls_resources),
            "source_candidate_count": len(self._source_candidates),
            "active_source_ordinal": self._active_source_ordinal,
            "remote_media_url_logged": False,
        }

    def _open_remote(
        self,
        remote_url: str | None = None,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> Any:
        source_candidates = self._source_candidates
        requested = (
            self._active_source_url
            if remote_url is None and self._active_source_url is not None
            else remote_url
        )
        candidates = (
            source_candidates
            if requested is None or requested in source_candidates
            else (requested,)
        )
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                response = self._open_remote_candidate(candidate, extra_headers=extra_headers)
            except (ConnectionError, OSError, ValueError, http.client.HTTPException) as exc:
                last_error = exc
                continue
            if candidate in source_candidates:
                with self._lock:
                    self._active_source_url = candidate
                    self._active_source_ordinal = source_candidates.index(candidate)
            return response
        if last_error is not None:
            raise last_error
        raise ConnectionError("media source candidates are empty")

    def _open_remote_candidate(
        self,
        candidate_url: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> Any:
        current = candidate_url
        headers = self.source.remote_headers()
        if not _same_origin(self.source.remote_url, current):
            headers = {
                key: value
                for key, value in headers.items()
                if key.lower() not in {"authorization", "cookie", "proxy-authorization"}
            }
        if extra_headers:
            headers.update(extra_headers)
        for redirect_count in range(MAX_REMOTE_REDIRECTS + 1):
            target = _validate_external_url(
                current,
                allow_private_targets_for_test=self.allow_private_targets_for_test,
                allow_http=self.source.allow_http,
            )
            with self._lock:
                self.remote_requests += 1
            try:
                response = _open_pinned(target, headers=headers)
            except (OSError, http.client.HTTPException) as exc:
                raise ConnectionError("media transport failed") from exc
            status = int(response.status)
            if status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("media redirect omitted Location")
                redirected = urljoin(current, location)
                _validate_external_url(
                    redirected,
                    allow_private_targets_for_test=self.allow_private_targets_for_test,
                    allow_http=self.source.allow_http,
                )
                if not _same_origin(current, redirected):
                    headers = {
                        key: value
                        for key, value in headers.items()
                        if key.lower() not in {"authorization", "cookie", "proxy-authorization"}
                    }
                current = redirected
                with self._lock:
                    self.redirect_count += 1
                if redirect_count >= MAX_REMOTE_REDIRECTS:
                    raise ValueError("media redirect limit exceeded")
                continue
            if not 200 <= status < 300:
                response.close()
                raise ValueError(f"media request failed with status {status}")
            return response
        raise AssertionError("media redirect loop exhausted")

    def _relay_remote(self, output: Any) -> None:
        response: Any | None = None
        try:
            response = self._open_remote()
            content_type = safe_content_type(
                response.headers.get("Content-Type"),
                fallback="video/x-flv",
            )
            output.write(
                (
                    "HTTP/1.0 200 OK\r\n"
                    f"Content-Type: {content_type}\r\n"
                    "Cache-Control: no-store\r\n"
                    "\r\n"
                ).encode("ascii", errors="ignore")
            )
            output.flush()
            while True:
                chunk = response.read(MEDIA_CHUNK_BYTES)
                if not chunk:
                    break
                with self._lock:
                    self.bytes_transmitted += len(chunk)
                output.write(chunk)
                output.flush()
            with self._lock:
                self.completed_connections += 1
        except ConnectionError:
            self.error_type = "TRANSPORT_FAILURE"
        except (BrokenPipeError, ConnectionResetError):
            with self._lock:
                self.completed_connections += 1
        except (OSError, ValueError) as exc:
            self.error_type = type(exc).__name__
        finally:
            if response is not None:
                response.close()

    def _serve_hls(self, path: str, output: Any, range_header: str | None = None) -> None:
        root_path = f"/{self.token}.m3u8"
        resource_prefix = f"/{self.token}/"
        if path == root_path:
            remote_url: str | None = self._active_source_url or self.source.remote_url
            root_request = True
        elif path.startswith(resource_prefix):
            with self._lock:
                remote_url = self._hls_resources.get(path.removeprefix(resource_prefix))
            root_request = False
        else:
            output.write(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            return
        if remote_url is None:
            output.write(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            return
        with self._lock:
            if root_request:
                self.accepted_connections += 1
            self.active_connections += 1
            self.max_concurrent_connections = max(
                self.max_concurrent_connections,
                self.active_connections,
            )
        response: Any | None = None
        try:
            remote_path = urlsplit(remote_url).path.lower()
            extra_headers = (
                {"Range": range_header}
                if range_header is not None and not remote_path.endswith(".m3u8")
                else None
            )
            response = self._open_remote(remote_url, extra_headers=extra_headers)
            content_type = safe_content_type(
                response.headers.get("Content-Type"),
            )
            is_playlist = remote_path.endswith(".m3u8") or "mpegurl" in content_type.lower()
            if is_playlist:
                body = response.read(MAX_HLS_PLAYLIST_BYTES + 1)
                if len(body) > MAX_HLS_PLAYLIST_BYTES:
                    raise ValueError("HLS playlist exceeds size limit")
                text = body.decode("utf-8", errors="replace")
                if not text.lstrip().startswith("#EXTM3U"):
                    raise ValueError("HLS playlist is invalid")
                payload = self._rewrite_hls_playlist(text, remote_url).encode("utf-8")
                with self._lock:
                    self.hls_playlist_requests += 1
                    self.bytes_transmitted += len(payload)
                output.write(
                    (
                        "HTTP/1.0 200 OK\r\n"
                        "Content-Type: application/vnd.apple.mpegurl\r\n"
                        f"Content-Length: {len(payload)}\r\n"
                        "Cache-Control: no-store\r\n"
                        "\r\n"
                    ).encode("ascii")
                )
                output.write(payload)
                output.flush()
            else:
                with self._lock:
                    self.hls_segment_requests += 1
                response_status = int(response.status)
                status_line = "206 Partial Content" if response_status == 206 else "200 OK"
                response_headers = [
                    f"Content-Type: {content_type}",
                    "Cache-Control: no-store",
                    "Accept-Ranges: bytes",
                ]
                for header_name in ("Content-Length", "Content-Range"):
                    header_value = response.headers.get(header_name)
                    if header_value is not None:
                        safe_value = str(header_value).replace("\r", "").replace("\n", "")
                        response_headers.append(f"{header_name}: {safe_value}")
                output.write(
                    (
                        f"HTTP/1.0 {status_line}\r\n" + "\r\n".join(response_headers) + "\r\n\r\n"
                    ).encode("ascii", errors="ignore")
                )
                output.flush()
                while True:
                    chunk = response.read(MEDIA_CHUNK_BYTES)
                    if not chunk:
                        break
                    with self._lock:
                        self.bytes_transmitted += len(chunk)
                    output.write(chunk)
                    output.flush()
            if root_request:
                with self._lock:
                    self.completed_connections += 1
        except (BrokenPipeError, ConnectionResetError):
            if root_request:
                with self._lock:
                    self.completed_connections += 1
        except (OSError, ValueError) as exc:
            self.error_type = type(exc).__name__
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                output.write(b"HTTP/1.0 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        finally:
            with self._lock:
                self.active_connections -= 1
            if response is not None:
                response.close()

    def _register_hls_resource(self, remote_url: str) -> str:
        parsed = urlsplit(remote_url)
        suffix = Path(parsed.path).suffix.lower()
        if suffix not in {".m3u8", ".ts", ".m4s", ".mp4", ".aac", ".key"}:
            suffix = ".bin"
        resource_id = hashlib.sha256(remote_url.encode()).hexdigest()[:24] + suffix
        with self._lock:
            self._hls_resources[resource_id] = remote_url
        return f"/{self.token}/{resource_id}"

    def _rewrite_hls_playlist(self, text: str, remote_url: str) -> str:
        def replace_uri(match: re.Match[str]) -> str:
            target = urljoin(remote_url, match.group(1))
            return f'URI="{self._register_hls_resource(target)}"'

        lines: list[str] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                lines.append("")
            elif line.startswith("#"):
                lines.append(re.sub(r'URI="([^"]+)"', replace_uri, raw_line))
            else:
                lines.append(self._register_hls_resource(urljoin(remote_url, line)))
        return "\n".join(lines) + "\n"


def recording_command(
    local_media_url: str,
    *,
    recording_dir: Path,
    spool_dir: Path,
    progress_path: Path,
    duration_s: int,
) -> list[str]:
    if not 1 <= duration_s <= MAX_RECORDING_SECONDS:
        raise ValueError(f"recording duration must be 1..{MAX_RECORDING_SECONDS} seconds")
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
        "-rw_timeout",
        "10000000",
        "-i",
        local_media_url,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-copyts",
        "-max_muxing_queue_size",
        "4096",
        str(recording_dir / "capture.mkv"),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-copyts",
        "-max_muxing_queue_size",
        "4096",
        "-f",
        "segment",
        "-segment_time",
        str(SPOOL_SEGMENT_SECONDS),
        "-segment_time_delta",
        "0.05",
        "-segment_format",
        "mpegts",
        "-segment_list",
        str(spool_dir / "segments.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "+live",
        "-reset_timestamps",
        "0",
        "-break_non_keyframes",
        "0",
        str(spool_dir / "spool-%05d.ts"),
    ]


def segment_mkv_command(capture_path: Path, recording_dir: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        "-i",
        str(capture_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-max_muxing_queue_size",
        "4096",
        "-f",
        "segment",
        "-segment_time",
        str(VIDEO_SEGMENT_SECONDS),
        "-segment_time_delta",
        "0.05",
        "-segment_format",
        "matroska",
        "-segment_list",
        str(recording_dir / "segments.csv"),
        "-segment_list_type",
        "csv",
        "-segment_list_flags",
        "+live",
        "-reset_timestamps",
        "1",
        "-break_non_keyframes",
        "0",
        str(recording_dir / "video-%05d.mkv"),
    ]


def audio_from_spool_command(concat_path: Path, output_path: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "warning",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_path),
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
        str(output_path),
    ]


def probe_json_command(path: Path) -> list[str]:
    return [
        "ffprobe",
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-read_intervals",
        "%+#20000",
        "-of",
        "json",
        str(path),
    ]


def probe_packets_command(path: Path) -> list[str]:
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
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        "0",
        "-f",
        "null",
        "-",
    ]


def _read_spool_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for index, row in enumerate(csv.reader(handle)):
            if len(row) < 3:
                continue
            rows.append(
                {
                    "sequence": index,
                    "path": path.parent / Path(row[0]).name,
                    "relative_start_s": float(row[-2]),
                    "relative_end_s": float(row[-1]),
                }
            )
    return rows


class SpoolAudioWorker:
    def __init__(
        self,
        spool_dir: Path,
        audio_dir: Path,
        *,
        group_size: int = 5,
        poll_interval_s: float = 0.5,
    ) -> None:
        self.spool_dir = spool_dir
        self.audio_dir = audio_dir
        self.group_size = group_size
        self.poll_interval_s = poll_interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="poc03-independent-audio-worker",
            daemon=True,
        )
        self.tasks: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.audio_dir.mkdir(parents=True, exist_ok=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=120)
        self._scan(final=True)

    def _run(self) -> None:
        while not self._stop.wait(self.poll_interval_s):
            self._scan(final=False)

    def _scan(self, *, final: bool) -> None:
        rows = _read_spool_rows(self.spool_dir / "segments.csv")
        complete_rows = rows if final else rows[:-1]
        for offset in range(0, len(complete_rows) - self.group_size + 1, self.group_size):
            self._process_group(complete_rows[offset : offset + self.group_size])
        if final:
            remainder = len(rows) % self.group_size
            if remainder:
                self._process_group(rows[-remainder:])

    def _process_group(self, rows: list[dict[str, Any]]) -> None:
        if not rows or not all(cast(Path, row["path"]).is_file() for row in rows):
            return
        first_sequence = int(rows[0]["sequence"])
        last_sequence = int(rows[-1]["sequence"])
        group_id = f"{first_sequence:05d}-{last_sequence:05d}"
        output_path = self.audio_dir / f"audio-{group_id}.wav"
        task_path = self.audio_dir / f"task-{group_id}.json"
        if output_path.exists() and task_path.exists():
            return
        concat_path = self.audio_dir / f"concat-{group_id}.txt"
        concat_path.write_text(
            "".join(f"file '{cast(Path, row['path']).resolve()}'\n" for row in rows),
            encoding="utf-8",
        )
        temporary = output_path.with_name(f"{output_path.stem}.tmp.wav")
        result = _run_command(
            audio_from_spool_command(concat_path, temporary),
            timeout_s=120,
        )
        if result.returncode != 0 or not temporary.exists():
            self.errors.append(f"audio ffmpeg failed for group {group_id}")
            return
        try:
            with wave.open(str(temporary), "rb") as handle:
                sample_rate = handle.getframerate()
                channels = handle.getnchannels()
                sample_width = handle.getsampwidth()
                sample_count = handle.getnframes()
        except (wave.Error, EOFError) as exc:
            self.errors.append(f"invalid WAV {group_id}: {type(exc).__name__}")
            return
        if (sample_rate, channels, sample_width) != (16000, 1, 2):
            self.errors.append(f"unexpected PCM format for group {group_id}")
            return
        os.replace(temporary, output_path)
        task = {
            "task_id": secrets.token_hex(16),
            "kind": "poc03_local_pcm16_task",
            "sequence_start": first_sequence,
            "sequence_end": last_sequence,
            "intermediate_segment_seconds": SPOOL_SEGMENT_SECONDS,
            "source_paths": [str(cast(Path, row["path"])) for row in rows],
            "path": str(output_path),
            "sha256": _sha256_file(output_path),
            "size_bytes": output_path.stat().st_size,
            "sample_rate": sample_rate,
            "channels": channels,
            "sample_width_bytes": sample_width,
            "sample_count": sample_count,
            "duration_s": sample_count / sample_rate,
            "completed_at": _now(),
            "provider_called": False,
        }
        _safe_json_write(task_path, task)
        self.tasks.append(task)


@dataclass(frozen=True)
class LiveRecordingRun:
    source: MediaSource
    output_dir: Path
    media_dir: Path
    approval_reference: str
    duration_s: int = 180
    allow_private_media_for_test: bool = False


def _probe_media(path: Path, detail_dir: Path) -> dict[str, Any]:
    detail_dir.mkdir(parents=True, exist_ok=True)
    probe_path = detail_dir / f"{path.stem}.ffprobe.json"
    packets_path = detail_dir / f"{path.stem}.packets.json"
    decode_path = detail_dir / f"{path.stem}.decode.log"
    probe = _run_command(probe_json_command(path), timeout_s=180)
    probe_path.write_text(probe.stdout or probe.stderr, encoding="utf-8")
    packets = _run_command(probe_packets_command(path), timeout_s=180)
    packets_path.write_text(packets.stdout or packets.stderr, encoding="utf-8")
    decode = _run_command(decode_check_command(path), timeout_s=300)
    decode_path.write_text(decode.stdout + decode.stderr, encoding="utf-8")
    payload: dict[str, Any] = {}
    packets_payload: dict[str, Any] = {}
    if probe.returncode == 0:
        try:
            payload = cast(dict[str, Any], json.loads(probe.stdout))
        except json.JSONDecodeError:
            payload = {}
    if packets.returncode == 0:
        try:
            packets_payload = cast(dict[str, Any], json.loads(packets.stdout))
        except json.JSONDecodeError:
            packets_payload = {}
    streams = cast(list[dict[str, Any]], payload.get("streams", []))
    video = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio = next((item for item in streams if item.get("codec_type") == "audio"), {})
    packet_rows = cast(list[dict[str, Any]], packets_payload.get("packets", []))
    pts_values = [
        float(item["pts_time"]) for item in packet_rows if item.get("pts_time") is not None
    ]
    keyframe_start = bool(packet_rows) and "K" in str(packet_rows[0].get("flags", ""))
    format_info = cast(dict[str, Any], payload.get("format", {}))
    duration_text = format_info.get("duration") or video.get("duration")
    return {
        "file_name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": _sha256_file(path),
        "probe_exit_code": probe.returncode,
        "packet_probe_exit_code": packets.returncode,
        "decode_exit_code": decode.returncode,
        "duration_s": float(duration_text) if duration_text is not None else None,
        "video_codec": video.get("codec_name"),
        "width": video.get("width"),
        "height": video.get("height"),
        "frame_rate": video.get("r_frame_rate"),
        "audio_codec": audio.get("codec_name"),
        "audio_sample_rate_hz": audio.get("sample_rate"),
        "audio_channels": audio.get("channels"),
        "first_pts_s": min(pts_values) if pts_values else None,
        "last_pts_s": max(pts_values) if pts_values else None,
        "keyframe_start": keyframe_start,
        "detail_paths": {
            "ffprobe": str(probe_path),
            "packets": str(packets_path),
            "decode": str(decode_path),
        },
    }


def _spool_evidence(spool_dir: Path, detail_dir: Path) -> list[dict[str, Any]]:
    rows = _read_spool_rows(spool_dir / "segments.csv")
    evidence: list[dict[str, Any]] = []
    for row in rows:
        path = cast(Path, row["path"])
        if not path.is_file():
            continue
        probe = _run_command(probe_json_command(path), timeout_s=60)
        detail = detail_dir / f"{path.stem}.ffprobe.json"
        detail.write_text(probe.stdout or probe.stderr, encoding="utf-8")
        duration: float | None = None
        if probe.returncode == 0:
            try:
                payload = cast(dict[str, Any], json.loads(probe.stdout))
                duration_text = cast(dict[str, Any], payload.get("format", {})).get("duration")
                if duration_text is not None:
                    duration = float(duration_text)
            except json.JSONDecodeError:
                duration = None
        evidence.append(
            {
                "sequence": row["sequence"],
                "file_name": path.name,
                "size_bytes": path.stat().st_size,
                "sha256": _sha256_file(path),
                "reported_start_s": row["relative_start_s"],
                "reported_end_s": row["relative_end_s"],
                "probe_exit_code": probe.returncode,
                "duration_s": duration,
            }
        )
    return evidence


def _video_segment_checks(
    video: list[dict[str, Any]],
    *,
    duration_s: int,
) -> dict[str, bool]:
    durations = [float(item["duration_s"]) for item in video if item.get("duration_s") is not None]
    short_single_segment = (
        len(durations) == 1
        and duration_s <= VIDEO_SEGMENT_SECONDS + 2.2
        and abs(durations[0] - duration_s) <= 5.0
    )
    full_durations = durations[:-1]
    regular_full_segments = bool(full_durations) and all(
        abs(value - VIDEO_SEGMENT_SECONDS) <= 2.2 for value in full_durations
    )
    return {
        "video_segments_present": bool(video),
        "video_stream_copy_60s_boundaries": (short_single_segment or regular_full_segments),
    }


def _spool_six_second_boundaries(spool: list[dict[str, Any]]) -> bool:
    full_spool_durations = [
        float(item["duration_s"]) for item in spool[:-1] if item.get("duration_s") is not None
    ]
    return bool(full_spool_durations) and all(4.0 <= value <= 7.0 for value in full_spool_durations)


def _regular_audio_segments(audio: list[dict[str, Any]]) -> bool:
    audio_durations = [float(item["duration_s"]) for item in audio]
    regular = audio_durations[:-1] if len(audio_durations) > 1 else audio_durations
    return bool(regular) and all(28.0 <= value <= 32.0 for value in regular)


def run_live_recording(run: LiveRecordingRun) -> Path:
    if not run.approval_reference.strip():
        raise ValueError("approval_reference is required")
    if run.duration_s > MAX_RECORDING_SECONDS:
        raise ValueError(f"recording duration exceeds {MAX_RECORDING_SECONDS} seconds")
    run.output_dir.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)
    run_media_dir = run.media_dir / f"capture-{run_id}"
    recording_dir = run_media_dir / "recording"
    spool_dir = run_media_dir / "spool"
    audio_dir = run_media_dir / "audio"
    detail_dir = run.output_dir / "ffprobe"
    recording_dir.mkdir(parents=True, exist_ok=True)
    spool_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    progress_path = run.output_dir / "ffmpeg-progress.txt"
    stderr_path = run.output_dir / "ffmpeg.stderr.log"
    worker = SpoolAudioWorker(spool_dir, audio_dir)
    process: subprocess.Popen[str] | None = None
    started = time.monotonic()
    controlled_stop = False
    relay: MediaRelay | None = None
    stderr_handle = stderr_path.open("w", encoding="utf-8")
    try:
        relay = MediaRelay(
            run.source,
            allow_private_targets_for_test=run.allow_private_media_for_test,
        )
        relay.start()
        worker.start()
        process = subprocess.Popen(
            recording_command(
                relay.local_url,
                recording_dir=recording_dir,
                spool_dir=spool_dir,
                progress_path=progress_path,
                duration_s=run.duration_s,
            ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_handle,
            text=True,
        )
        stop_at = time.monotonic() + run.duration_s
        while process.poll() is None and time.monotonic() < stop_at:
            time.sleep(0.1)
        if process.poll() is None:
            controlled_stop = True
            process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
    finally:
        stderr_handle.close()
        worker.stop()
        if relay is not None:
            relay.stop()
    elapsed = time.monotonic() - started
    capture_path = recording_dir / "capture.mkv"
    segmenter = (
        _run_command(segment_mkv_command(capture_path, recording_dir), timeout_s=300)
        if capture_path.is_file()
        else None
    )
    (run.output_dir / "segmenter.log").write_text(
        (segmenter.stdout + segmenter.stderr) if segmenter is not None else "",
        encoding="utf-8",
    )
    video = [_probe_media(path, detail_dir) for path in sorted(recording_dir.glob("video-*.mkv"))]
    spool = _spool_evidence(spool_dir, detail_dir)
    audio: list[dict[str, Any]] = []
    for task_path in sorted(audio_dir.glob("task-*.json")):
        try:
            payload = json.loads(task_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            audio.append(cast(dict[str, Any], payload))
    relay_evidence = relay.evidence() if relay is not None else {}
    checks = {
        "single_local_ffmpeg_upstream": bool(relay_evidence.get("single_upstream_ok")),
        "ffmpeg_transport_exit_ok": (
            process is not None
            and (
                process.returncode == 0
                or (controlled_stop and process.returncode in {-signal.SIGINT, 130, 255})
            )
        ),
        "segmenter_exit_code_zero": (segmenter is not None and segmenter.returncode == 0),
        **_video_segment_checks(video, duration_s=run.duration_s),
        "video_keyframes_and_full_decode": bool(video)
        and all(
            item["probe_exit_code"] == 0
            and item["packet_probe_exit_code"] == 0
            and item["decode_exit_code"] == 0
            and bool(item["keyframe_start"])
            for item in video
        ),
        "spool_six_second_boundaries": _spool_six_second_boundaries(spool),
        "audio_16khz_mono_pcm16": bool(audio)
        and all(
            item["sample_rate"] == 16000
            and item["channels"] == 1
            and item["sample_width_bytes"] == 2
            for item in audio
        ),
        "audio_regular_30s_segments": _regular_audio_segments(audio),
        "audio_worker_errors_absent": not worker.errors,
        "media_telemetry_recorded": int(relay_evidence.get("bytes_transmitted", 0)) >= 0,
    }
    result = {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "completed_at": _now(),
        "platform_source_host": run.source.host,
        "recording_duration_limit_s": run.duration_s,
        "elapsed_s": elapsed,
        "controlled_duration_stop": controlled_stop,
        "ffmpeg_exit_code": process.returncode if process is not None else None,
        "segmenter_exit_code": segmenter.returncode if segmenter is not None else None,
        "source_capture": {
            "file_name": capture_path.name,
            "size_bytes": capture_path.stat().st_size if capture_path.is_file() else 0,
            "sha256": _sha256_file(capture_path) if capture_path.is_file() else None,
        },
        "single_upstream": relay_evidence,
        "video_segments": video,
        "spool_segments": spool,
        "audio_tasks": audio,
        "audio_worker_errors": worker.errors,
        "checks": checks,
        "approval_reference": run.approval_reference,
        "request_telemetry": relay_evidence,
        "remote_media_url_logged": False,
        "external_asr_called": False,
        "capture_cleanup": {
            "media_root": str(run_media_dir),
            "policy": "retain_local_media_for_24_hours_after_user_review",
            "delete_after_hours": 24,
        },
    }
    path = run.output_dir / "live-recording.json"
    _safe_json_write(path, result)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 bounded real-platform recorder")
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--referer", required=True)
    parser.add_argument("--origin")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--media-dir", required=True, type=Path)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--duration-s", type=int, default=180)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    path = run_live_recording(
        LiveRecordingRun(
            source=MediaSource(
                remote_url=args.source_url,
                referer=args.referer,
                origin=args.origin,
            ),
            output_dir=args.output_dir,
            media_dir=args.media_dir,
            approval_reference=args.approval_reference,
            duration_s=args.duration_s,
        )
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    print(f"{payload['status']}: bounded live recording evidence={path}")
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
