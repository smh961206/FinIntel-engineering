"""只绑定本机的独立 POC 工具。无供应商客户端或生产服务入口。"""

import argparse
import json
import os
import secrets
import threading
import webbrowser
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

from finintel_poc04.desk import Desk, Group, Save, materials
from finintel_poc04.listening import ROOT

WEB = Path(__file__).resolve().parents[1] / "review"
GROUP = TypeAdapter(Group)


def server(desk: Desk, port: int, bundle: Path) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)
    assets = {
        "/": (
            "text/html",
            (WEB / "index.html").read_text().replace("SESSION_TOKEN", token).encode(),
        ),
        "/desk.js": ("text/javascript", bundle.read_bytes()),
        "/style.css": ("text/css", (WEB / "style.css").read_bytes()),
    }
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def reply(self, data: bytes, mime: str = "application/json", code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' blob:; media-src blob:; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_api(self, method: Literal["GET", "POST"]) -> None:
            host = f"127.0.0.1:{http.server_port}"
            path = urlsplit(self.path).path
            if (
                self.headers.get("Host") != host
                or self.headers.get("Origin", f"http://{host}") != f"http://{host}"
            ):
                return self.reply(b"{}", code=403)
            if method == "GET" and path in assets:
                mime, data = assets[path]
                return self.reply(data, mime)
            if self.headers.get("X-Desk") != token:
                return self.reply(b"{}", code=403)
            try:
                with lock:
                    if method == "POST":
                        size = int(self.headers.get("Content-Length", "0"))
                        if path != "/save" or not 0 < size <= 65536:
                            raise ValueError("请求格式错误")
                        desk.save(Save.model_validate_json(self.rfile.read(size)))
                        data = json.dumps(desk.summary()).encode()
                    elif path == "/progress":
                        data = json.dumps(desk.summary()).encode()
                    elif path == "/chart-metrics":
                        data = json.dumps(desk.chart_metrics()).encode()
                    elif path == "/score":
                        data = json.dumps(desk.score()).encode()
                    elif path == "/export":
                        data = desk.export().encode()
                        mime = "text/markdown; charset=utf-8"
                        return self.reply(data, mime)
                    else:
                        _, kind, group, key = path.split("/")
                        g = GROUP.validate_python(group)
                        if kind == "media":
                            item = desk.find(g, key)
                            return self.reply(
                                item.path.read_bytes(), "image/png" if g == "chart" else "audio/wav"
                            )
                        if kind != "item":
                            raise ValueError("路径不可用")
                        data = json.dumps(desk.detail(g, key)).encode()
                self.reply(data)
            except ValidationError:
                self.reply(json.dumps("格式无效，请检查输入长度").encode(), code=400)
            except ValueError as exc:
                self.reply(json.dumps(str(exc)).encode(), code=409)
            except OSError:
                self.reply(json.dumps("读写失败，请检查素材和磁盘空间").encode(), code=500)

        def do_GET(self) -> None:
            self.handle_api("GET")

        def do_POST(self) -> None:
            self.handle_api("POST")

    http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return http


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--port", type=int, default=18764)
    args = parser.parse_args()
    os.umask(0o077)
    desk = Desk(materials(), ROOT / "desk-v1")
    with server(desk, args.port, WEB.parent / "artifacts/desk.js") as http:
        url = f"http://127.0.0.1:{http.server_port}/"
        print(f"本机复核台 {url}　按 Ctrl+C 退出", flush=True)
        if args.open:
            webbrowser.open(url)
        with suppress(KeyboardInterrupt):
            http.serve_forever()


if __name__ == "__main__":
    main()
