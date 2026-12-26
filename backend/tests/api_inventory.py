"""从已装配的 FastAPI 路由生成接口清单。仅限离线契约测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, get_args
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from finintel.app_runtime import RuntimeContext
from finintel.auth.service import SessionService
from finintel.config.models import EffectiveSettings, RuntimeConfig
from finintel.db.session import Database, DatabaseSettings
from finintel.main import create_app
from finintel.runtime.config import load_runtime_config

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "docs/architecture/api-current.md"
PREFIX = "/api/v1"
type Key = tuple[str, str]
type Operations = dict[Key, tuple[str | None, int]]

# 仅由 scripts/m004_integration_check.py 调用，不导出到业务客户端。
TEST_ONLY = {("/fake/tasks/{id}/pause", "POST"), ("/fake/tasks/{id}/resume", "POST")}


async def mounted_app(mode: str, socket: Path | None, tmp_path: Path) -> FastAPI:
    """通过正式 lifespan 装配路由，不执行请求、连接数据库或读取密钥。"""
    deployment = SimpleNamespace(config_dir=ROOT / "config", media_dir=tmp_path)
    settings = SimpleNamespace(deployment=deployment, runtime=SimpleNamespace(mode=mode))
    db = Database(DatabaseSettings(dsn="postgresql+psycopg://fixture@127.0.0.1/fixture"))
    runtime = RuntimeContext(
        settings=cast(EffectiveSettings, settings),
        database=db,
        session_service=Mock(spec=SessionService),
    )
    app = create_app(runtime=runtime, auth_socket=socket)
    try:
        with patch(
            "finintel.main.runtime_config_from_environment", return_value=load_runtime_config(ROOT)
        ):
            async with app.router.lifespan_context(app):
                assert app.state.business_runtime_mounted
                return app
    finally:
        await db.dispose()


def operations(app: FastAPI) -> Operations:
    routes: Operations = {}
    for route in iter_route_contexts(app.routes):
        path = route.path_format
        assert path is not None, route.name
        assert path.startswith(PREFIX + "/"), path
        assert route.methods, route.name
        for method in route.methods:
            key = path.removeprefix(PREFIX), method
            assert key not in routes, f"重复注册 {key}"
            routes[key] = route.operation_id, route.status_code or 200
    return routes


def render(formal: dict[str, Any], fake_app: FastAPI, tmp_path: Path) -> str:
    """按分支归类，同一分支的所有实际模式必须给出相同的方法、路径和响应声明。"""
    modes = get_args(RuntimeConfig.model_fields["mode"].annotation)
    assert "fake" in modes
    assert len(modes) > 1
    socket = tmp_path / "unused.sock"
    fake = operations(fake_app)
    auth = operations(asyncio.run(mounted_app("fake", socket, tmp_path)))
    common = {k: fake[k] for k in fake.keys() & auth.keys()}
    for mode in modes:
        if mode != "fake":
            assert operations(asyncio.run(mounted_app(mode, None, tmp_path))) == common, mode
            assert operations(asyncio.run(mounted_app(mode, socket, tmp_path))) == auth, mode

    contract = {
        (path, method.upper()): op
        for path, item in formal["paths"].items()
        for method, op in item.items()
        if method in {"get", "put", "post", "delete", "patch", "options", "head", "trace"}
    }
    registered = fake.keys() | auth.keys()
    assert registered - contract.keys() == TEST_ONLY
    assert fake.keys() - auth.keys() >= TEST_ONLY
    assert {key for key in registered if key[0].startswith("/fake/")} == fake.keys() - auth.keys()
    for group in (fake, auth):
        for key, (name, status) in group.items():
            if key in TEST_ONLY:
                continue
            assert name == contract[key]["operationId"], key
            assert str(status) in contract[key]["responses"], key

    lines = [
        "# API 当前注册清单",
        "",
        "由[契约测试](../../backend/tests/test_openapi_contract.py)按启动配置生成。"
        "参见[更新方式与限制](api-endpoints.md)，勿手改。路径省略 `/api/v1`。",
        "",
        f"契约共 {len(contract)} 项操作，其中 {len(registered - TEST_ONLY)} 项已注册。"
        f"无授权通道时 Fake 模式注册 {len(fake)} 项（含测试专用），"
        f"其他模式注册 {len(common)} 项。指定授权通道时统一注册 {len(auth)} 项。",
        "",
        "注册仅说明路由存在。权限、参数支持、服务部署和业务验收另行核实。",
    ]
    for title, keys in [
        ("所有模式共有", common.keys()),
        ("仅指定授权通道", auth.keys() - common.keys()),
        ("仅 Fake 且无授权通道", fake.keys() - common.keys() - TEST_ONLY),
        ("仅 Fake 集成测试，未纳入客户端契约", TEST_ONLY),
        ("仅有契约，当前所有模式均未注册", contract.keys() - registered),
    ]:
        lines.extend(["", f"## {title}（{len(keys)}）", ""])
        for path, method in sorted(keys):
            op = contract.get((path, method))
            label = f" · `{op['operationId']}`" if op else ""
            lines.append(f"- `{method} {path}`{label}")
    return "\n".join(lines) + "\n"
