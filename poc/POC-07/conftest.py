"""本目录的模拟测试禁止通过 Python 阻塞套接字联网。"""

import socket
from typing import Never

import pytest


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*args: object, **kwargs: object) -> Never:
        pytest.fail("POC-07 离线测试尝试解析域名或建立网络连接")

    monkeypatch.setattr(socket, "getaddrinfo", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
