"""按实际启动顺序冷加载，避免 pytest 已导入的模块掩盖循环依赖。"""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "entry",
    [
        "from finintel.entrypoints.auth_api import create_auth_app; create_auth_app()",
        "import finintel.main",
        "import finintel.entrypoints.auth_collector",
        "import finintel.entrypoints.collector",
        "import finintel.entrypoints.worker",
        "import finintel.entrypoints.scheduler",
    ],
)
def test_service_imports_in_fresh_interpreter(entry: str) -> None:
    # 不进入 ASGI lifespan 或任何服务的 main，不访问数据库、外部平台或密钥。
    subprocess.run(
        [sys.executable, "-B", "-c", entry],
        cwd=Path(__file__).resolve().parents[1] / "src",
        check=True,
        timeout=45,
    )
