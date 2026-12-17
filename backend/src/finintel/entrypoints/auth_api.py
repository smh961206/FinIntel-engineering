"""显式选择的授权 API 工厂。默认 finintel.main:app 仍为离线预览。"""

from pathlib import Path

from fastapi import FastAPI

from finintel.auth.channel import SOCKET
from finintel.main import create_app


def create_auth_app(*, socket: Path = SOCKET) -> FastAPI:
    """沿用 API 自有启动检查和会话服务。测试仅替换私有套接字位置。"""
    return create_app(auth_socket=socket)
