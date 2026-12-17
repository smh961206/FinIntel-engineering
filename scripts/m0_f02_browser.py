"""在本机临时端口用独立 Chromium 上下文检查两个标签页的会话。"""

import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import cast

import uvicorn
from playwright.sync_api import sync_playwright

from finintel.app_runtime import RuntimeContext
from finintel.auth.service import SessionService
from finintel.auth.store import MemorySessionStore
from finintel.main import create_app
from test_session_api import RuntimeStub, make_keyring, settings_for


def check() -> None:
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        root = Path(directory)
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        settings = settings_for(
            root,
            overrides={
                "FININTEL_ALLOWED_ORIGINS": origin,
                "FININTEL_PUBLIC_ORIGIN": origin,
            },
        )
        service = SessionService(
            settings=settings,
            store=MemorySessionStore(),
            keyring=make_keyring(root / "key"),
            password_verifier=None,
        )
        app = create_app(runtime=cast(RuntimeContext, RuntimeStub(settings, service)))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("测试服务未就绪")
                time.sleep(0.05)
            with sync_playwright() as driver:
                browser = driver.chromium.launch(channel="chrome", chromium_sandbox=True)
                context = browser.new_context()
                first, second = context.new_page(), context.new_page()
                for page in (first, second):
                    response = page.goto(origin + "/api/v1/session")
                    assert response
                    assert response.status == 200
                    assert page.evaluate("JSON.parse(document.body.innerText).authenticated")
                # 令牌只存在浏览器内，先打开的标签页使用其原始响应执行写请求。
                assert (
                    first.evaluate("""async () => {
                    const token = JSON.parse(document.body.innerText).csrf_token;
                    const response = await fetch('/api/v1/session/logout', {
                        method: 'POST',
                        headers: {'X-CSRF-Token': token, 'Idempotency-Key': crypto.randomUUID()}
                    });
                    return response.status;
                }""")
                    == 200
                )
                assert not context.cookies()
                browser.close()
                print("通过：Chromium 双标签页共享会话，原页面可注销，Cookie 已清除")
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    check()
