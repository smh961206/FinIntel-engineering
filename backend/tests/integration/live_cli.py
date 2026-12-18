"""在临时库上检查直播只读命令的退出码和输出边界。"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Literal


async def inspect_live(
    command: Literal["review_asr", "diagnose_tail", "trace_report"],
    code: int,
    *args: str,
    root: Path | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    env = {**os.environ, "FININTEL_DATABASE_URL": os.environ["M004_APP_ASYNC_DSN"]}
    env.pop("FININTEL_MEDIA_DIR", None)
    if root:
        env["FININTEL_MEDIA_DIR"] = str(root)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        f"finintel.entrypoints.{command}",
        *args,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        data = (query + "\n").encode() if query is not None else b""
        stdout, stderr = await asyncio.wait_for(process.communicate(data), timeout=45)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == code
    if root:
        assert str(root).encode() not in stdout + stderr
    if query:
        assert query.encode() not in stdout + stderr
    if code == 2:
        assert not stdout
    else:
        assert not stderr
    result = json.loads(stderr if code == 2 else stdout)
    assert isinstance(result, dict)
    return result
