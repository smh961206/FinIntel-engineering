"""ADR-050 只解析仓库授权配置。无须启动容器或读取本机部署密钥。"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("amd64", [False, True])
def test_current_boundary(tmp_path: Path, local: bool, amd64: bool) -> None:
    files = ["compose.yaml", "deploy/auth.compose.yaml"]
    if amd64:
        files.append("deploy/auth-amd64.compose.yaml")
    if local:
        files.append("deploy/auth-local.compose.yaml")
    args = ["docker", "compose", "--env-file", ".env.example"]
    for path in files:
        args.extend(["-f", path])
    output = subprocess.check_output(
        [*args, "config", "--format", "json"],
        cwd=ROOT,
        env={
            "HOME": os.environ["HOME"],
            "PATH": os.environ["PATH"],
            "FININTEL_SECRET_DIR": str(tmp_path / "unused-secrets"),
            "FININTEL_DATA_DIR": str(tmp_path / "unused-data"),
        },
    )
    cfg: dict[str, Any] = json.loads(output)
    services = cfg["services"]
    collector = services["collector"]
    assert set(collector["networks"]) == {"database"}
    assert cfg["networks"]["database"]["internal"]
    assert collector["user"] == "10001:10001"
    assert collector["read_only"]
    assert collector["cap_drop"] == ["ALL"]
    assert collector["platform"] == ("linux/amd64" if amd64 else "linux/arm64")
    suffix = "-amd64" if amd64 else ""
    assert set(collector["security_opt"]) == {
        "no-new-privileges:true",
        f"seccomp=./deploy/ci/m101-seccomp{suffix}.json",
    }
    for name in ("devices", "privileged", "ports", "cap_add", "pid", "volumes_from"):
        assert not collector.get(name), name
    assert (
        not {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"}
        & collector["environment"].keys()
    )
    mounts = {v["target"]: v for v in collector["volumes"]}
    expected = {"/run/finintel-auth", "/run/finintel-egress", "/data/media"}
    if local:
        expected.add("/app/src")
        assert mounts["/app/src"]["read_only"]
    assert set(mounts) == expected
    assert mounts["/run/finintel-egress"]["read_only"]
    assert {
        name
        for name, svc in services.items()
        if any(s["source"] == "platform_key" for s in svc.get("secrets", []))
    } == {"collector"}
    egress = services["auth-egress"]
    assert set(egress["networks"]) == {"egress"}
    assert not egress.get("secrets")
    assert not egress.get("ports")
    assert [
        (name, port["host_ip"], str(port["published"]))
        for name, svc in services.items()
        for port in svc.get("ports", [])
    ] == [("web", "127.0.0.1", "8080")]
