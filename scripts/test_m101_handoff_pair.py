"""宿主编排两个断网容器，不挂载 Docker 控制接口或业务目录。"""

import asyncio
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
FILES = (
    "m101_handoff_pair",
    "m101_handoff_collector",
    "m101_handoff_http",
    "m101_handoff_server",
    "m101_handoff_wire",
    "m101_platform_fixture",
    "m101_qr_diagnostic",
    "m101_sandbox",
    "m101_web_handoff",
    "test_m101_handoff_container",
    "test_m101_handoff_process",
)


async def output(*args: str) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=BASE / "apps/web" if args[0] == "node" else BASE, stdout=asyncio.subprocess.PIPE
    )
    data, _ = await proc.communicate()
    if proc.returncode:
        raise RuntimeError("演练准备或回收失败")
    return data


@asynccontextmanager
async def container(volume: str, role: str) -> AsyncIterator[asyncio.subprocess.Process]:
    api = role in ("api", "api-crash")
    mount = f"type=volume,src={volume},dst=/run/finintel-auth,volume-nocopy"
    files = [f"scripts/{name}.py" for name in FILES] + [
        "scripts/m101_web_handoff.html",
        "backend/src",
    ]
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--network=none",
        "--init",
        "--user=10001:10001",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--security-opt=seccomp=./deploy/ci/m101-seccomp.json",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=512m,mode=1777",
        "--tmpfs=/home/finintel:rw,noexec,nosuid,nodev,size=128m,uid=10001,gid=10001,mode=0700",
        "--shm-size=512m",
        "-e",
        "PYTHONPATH=/probe/backend/src",
        *(f"--volume={BASE / file}:/probe/{file}:ro" for file in files),
        "--mount",
        mount + (",readonly" if api else ""),
        "--entrypoint=python",
        "finintel-collector:linux-arm64",
        "/probe/scripts/m101_handoff_pair.py",
        role,
        *([] if api else ["--repeat"]),
        cwd=BASE,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        if not api:
            await expect(proc, b"ready")
        yield proc
    finally:
        if proc.stdin:
            proc.stdin.close()
        expected = 71 if role == "crash" else 0
        if await asyncio.wait_for(proc.wait(), 110) != expected:
            raise RuntimeError(f"演练容器 {role} 异常退出")


async def expect(proc: asyncio.subprocess.Process, marker: bytes) -> None:
    assert proc.stdout
    while line := await proc.stdout.readline():
        if marker and line == marker + b"\n":
            return
        if not line.decode().startswith(("通过：", "React 通过：")):
            raise RuntimeError("未知的演练输出")
        print(line.decode().strip(), flush=True)
    if marker:
        raise RuntimeError("演练提前退出")


async def main() -> None:
    if not __debug__:
        raise RuntimeError("必须启用断言")
    if sys.argv[1:] not in ([], ["--crash"]):
        raise SystemExit("仅允许默认测试或 --crash")
    crash = bool(sys.argv[1:])
    script = await output("node", "build-handoff.mjs")
    shared = (
        (
            await output(
                "docker",
                "volume",
                "create",
                "--driver",
                "local",
                "--opt",
                "type=tmpfs",
                "--opt",
                "device=tmpfs",
                "--opt",
                "o=size=1m,uid=10001,gid=10001,mode=0700",
            )
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{64}", shared):
        raise RuntimeError("临时卷标识异常")
    try:
        async with asyncio.timeout(120):
            async with (
                container(shared, "crash" if crash else "collector") as first,
                container(shared, "api-crash" if crash else "api") as api,
            ):
                assert api.stdin
                assert first.stdin
                api.stdin.write(str(len(script)).encode() + b"\n" + script)
                await api.stdin.drain()
                if crash:
                    await expect(api, b"restart")
                    if await first.wait() != 71:
                        raise RuntimeError("未命中预期故障点")
                else:
                    await expect(api, b"stop")
                    first.stdin.close()
                    if await first.wait():
                        raise RuntimeError("旧 Collector 未正常退出")
                    api.stdin.write(b"go\n")
                    await expect(api, b"restart")
                async with container(shared, "recover" if crash else "collector"):
                    api.stdin.write(b"go\n")
                    await expect(api, b"")
    finally:
        await output("docker", "volume", "rm", shared)
        print("本次临时卷已回收")


if __name__ == "__main__":
    asyncio.run(main())
