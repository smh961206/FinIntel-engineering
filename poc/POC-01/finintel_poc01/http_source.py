from __future__ import annotations

import mimetypes
import threading
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .models import utc_now


def parse_byte_range(header: str, size: int) -> tuple[int, int] | None:
    if not header.startswith("bytes=") or "," in header:
        return None
    value = header.removeprefix("bytes=")
    start_text, separator, end_text = value.partition("-")
    if not separator:
        return None
    try:
        if start_text:
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
        else:
            suffix = int(end_text)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


@dataclass
class RequestRecord:
    occurred_at: str
    method: str
    path: str
    status: int
    range_header: str | None
    body_bytes: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "occurred_at": self.occurred_at,
            "method": self.method,
            "path": self.path,
            "status": self.status,
            "range": self.range_header,
            "body_bytes": self.body_bytes,
        }


class SourceServerState:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.network_down = False
        self.total_requests = 0
        self.total_body_bytes = 0
        self.source_body_bytes = 0
        self.error_responses = 0
        self.records: list[RequestRecord] = []
        self.browser_results: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def set_network_down(self, value: bool) -> None:
        with self._lock:
            self.network_down = value

    def is_network_down(self) -> bool:
        with self._lock:
            return self.network_down

    def record(self, record: RequestRecord) -> None:
        with self._lock:
            self.records.append(record)
            self.total_requests += 1
            self.total_body_bytes += record.body_bytes
            if record.path.startswith(("/source/", "/data/sources/")):
                self.source_body_bytes += record.body_bytes
            if record.status >= 400:
                self.error_responses += 1

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "total_requests": self.total_requests,
                "total_body_bytes": self.total_body_bytes,
                "source_body_bytes": self.source_body_bytes,
                "error_responses": self.error_responses,
            }

    def records_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [record.as_dict() for record in self.records]

    def add_browser_result(self, result: dict[str, Any]) -> None:
        with self._lock:
            self.browser_results.append(result)

    def browser_results_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.browser_results)


class SourceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], state: SourceServerState) -> None:
        self.state = state
        super().__init__(address, SourceRequestHandler)


class SourceRequestHandler(BaseHTTPRequestHandler):
    server: SourceHTTPServer
    protocol_version = "HTTP/1.1"

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def log_message(self, format: str, *args: object) -> None:
        return

    def _serve(self, send_body: bool) -> None:
        parsed = urlsplit(self.path)
        request_path = unquote(parsed.path)
        if request_path == "/browser-result":
            result = {
                key: values[-1] if values else "" for key, values in parse_qs(parsed.query).items()
            }
            result["received_at"] = utc_now()
            self.server.state.add_browser_result(result)
            self._record(f"{request_path}?{parsed.query}", HTTPStatus.NO_CONTENT, 0)
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if request_path.startswith(("/source/", "/data/sources/")) and (
            self.server.state.is_network_down()
        ):
            self._record(request_path, HTTPStatus.SERVICE_UNAVAILABLE, 0)
            self._send_error(HTTPStatus.SERVICE_UNAVAILABLE, "simulated source network outage")
            return
        if request_path in ("", "/"):
            self._send_error(HTTPStatus.NOT_FOUND, "not found")
            return

        relative = request_path.lstrip("/")
        candidate = (self.server.state.root / relative).resolve()
        if not candidate.is_relative_to(self.server.state.root):
            self._record(request_path, HTTPStatus.FORBIDDEN, 0)
            self._send_error(HTTPStatus.FORBIDDEN, "path outside media root")
            return
        if not candidate.is_file():
            self._record(request_path, HTTPStatus.NOT_FOUND, 0)
            self._send_error(HTTPStatus.NOT_FOUND, "file not found")
            return

        size = candidate.stat().st_size
        content_type = self._content_type(candidate)
        range_header = self.headers.get("Range")
        if range_header:
            byte_range = parse_byte_range(range_header, size)
            if byte_range is None:
                self._record(request_path, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, 0)
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            start, end = byte_range
            length = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if send_body:
                sent = self._copy_file(candidate, start, length)
                self._record(request_path, HTTPStatus.PARTIAL_CONTENT, sent)
            else:
                self._record(request_path, HTTPStatus.PARTIAL_CONTENT, 0)
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header(
            "Cache-Control",
            "no-cache" if candidate.name.endswith(".m3u8") else "no-store",
        )
        self.send_header("Connection", "close")
        self.end_headers()
        if send_body:
            sent = self._copy_file(candidate, 0, size)
            self._record(request_path, HTTPStatus.OK, sent)
        else:
            self._record(request_path, HTTPStatus.OK, 0)

    def _copy_file(self, path: Path, offset: int, length: int) -> int:
        sent = 0
        remaining = length
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                while remaining > 0:
                    chunk = handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return sent

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        body = f"{status.value} {message}\n".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _record(self, path: str, status: int, body_bytes: int) -> None:
        self.server.state.record(
            RequestRecord(
                occurred_at=utc_now(),
                method=self.command,
                path=path,
                status=int(status),
                range_header=self.headers.get("Range"),
                body_bytes=body_bytes,
            )
        )

    @staticmethod
    def _content_type(path: Path) -> str:
        if path.suffix == ".m3u8":
            return "application/vnd.apple.mpegurl"
        if path.suffix == ".ts":
            return "video/mp2t"
        if path.suffix == ".mkv":
            return "video/x-matroska"
        if path.suffix == ".mp4":
            return "video/mp4"
        guessed, _ = mimetypes.guess_type(path.name)
        return guessed or "application/octet-stream"


def start_http_server(
    root: Path,
    host: str = "127.0.0.1",
    port: int = 0,
) -> tuple[SourceHTTPServer, threading.Thread]:
    state = SourceServerState(root)
    server = SourceHTTPServer((host, port), state)
    thread = threading.Thread(target=server.serve_forever, name="poc01-http", daemon=True)
    thread.start()
    return server, thread
