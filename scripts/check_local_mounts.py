"""本机部署检查。标准输入仅接收 docker compose config --format json，禁止打印原文。"""

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

DB = {"db_admin", "db_owner", "db_app", "db_backup", "db_collector"}
SECRETS = {
    "db": DB,
    "migrate": {"db_owner"},
    "recover": {"db_app"},
    "collector": {"db_app", "db_collector", "platform_key"},
    "worker": {"db_app", "provider_key"},
    "scheduler": {"db_app"},
    "api": {"db_app", "password_hash", "session_key", "provider_key"},
}
DATA = {
    "recover": {"media"},
    "collector": {"media"},
    "worker": {"media", "models", "backups", "exports"},
    "api": {"media", "exports"},
}
Mounts = dict[str, tuple[str, bool]]


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def check_private(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    require(check(info.st_mode) and path.resolve() == path, "路径类型错误或含符号链接")
    require(info.st_uid == os.getuid(), "目录或文件不属于当前用户")
    require(
        stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o400), "私有权限错误"
    )
    if not directory:
        require(info.st_size > 0, "空凭据文件")


def expected(config: dict[str, Any], root: Path) -> dict[str, Mounts]:
    project = config["name"]
    require(project == "finintel-demo", "项目名不匹配")
    secrets = root / "secrets" / project
    data = root / "data" / project
    for parent in (secrets, data):
        check_private(parent, directory=True)
    for name in set().union(*SECRETS.values()):
        check_private(secrets / name, directory=False)
    for name in DATA["worker"]:
        folder = data / name
        require(folder.is_dir() and folder.resolve() == folder, "数据目录缺失或重定向")
        require(not (folder.stat().st_mode & 0o022), "数据目录有额外写权限")

    result: dict[str, Mounts] = {}
    for role, service in config["services"].items():
        mounts: Mounts = {}
        for item in service.get("secrets", []):
            target = item["target"]
            source = config["secrets"][item["source"]]["file"]
            require(target in SECRETS.get(role, set()), f"{role} 获得额外凭据")
            require("/run/secrets/" + target not in mounts, "凭据挂载重复")
            require(source == str(secrets / target), f"{role} 凭据源不匹配")
            mounts["/run/secrets/" + target] = (source, True)
        require(len(mounts) == len(SECRETS.get(role, set())), f"{role} 缺少凭据")
        data_names: set[str] = set()
        for volume in service.get("volumes", []):
            target = volume["target"]
            if volume["type"] == "bind":
                source_path = Path(volume["source"]).resolve()
                require(source_path.is_relative_to(root), f"{role} 使用工作区外的挂载")
            require(not target.startswith("/run/secrets"), "禁止卷覆盖凭据")
            require(target != "/data" and target not in mounts, "数据卷覆盖或重复")
            if target == "/var/lib/postgresql/data":
                require(role == "db" and volume["type"] == "volume", "PG 卷错误")
                require(not volume.get("read_only"), "数据库卷不可只读")
                name = config["volumes"][volume["source"]]["name"]
                require(name == project + "_pgdata", "不能切换到其他 PG 卷")
                mounts[target] = (name, False)
            elif target.startswith("/data/"):
                name = target.removeprefix("/data/")
                readonly = role in {"api", "recover"}
                require(
                    volume["type"] == "bind" and volume["source"] == str(data / name),
                    f"{role} 数据源不匹配",
                )
                require(
                    volume.get("read_only", False) == readonly, f"{role} 读写模式不匹配"
                )
                mounts[target] = (volume["source"], readonly)
                data_names.add(name)
        require(data_names == DATA.get(role, set()), f"{role} 数据目录集合错误")
        result[role] = mounts
    require(SECRETS.keys() <= result.keys(), "缺少必要服务")
    require("/var/lib/postgresql/data" in result["db"], "未指定数据库卷")
    return result


def running(role: str, mounts: Mounts) -> None:
    name = f"finintel-demo-{role}-1"
    raw = subprocess.check_output(
        ["docker", "inspect", "--format", "{{json .Mounts}}", name],
        stderr=subprocess.DEVNULL,
    )
    volumes = json.loads(raw)
    for volume in volumes:
        if volume["Type"] == "bind":
            require(
                Path(volume["Source"])
                .resolve()
                .is_relative_to(Path(__file__).resolve().parents[1]),
                f"{role} 仍挂载工作区外目录",
            )
    actual = {
        m["Destination"]: (
            m["Name"] if m["Type"] == "volume" else m["Source"],
            not m["RW"],
        )
        for m in volumes
        if m["Destination"].startswith(("/run/secrets/", "/data/"))
        or m["Destination"] == "/var/lib/postgresql/data"
    }
    require(actual == mounts, f"{role} 实际挂载与配置不同")
    for path in mounts:
        if path.startswith("/run/secrets/"):
            subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "sh",
                    "-c",
                    'test -s "$1" && test -r "$1" && dd if="$1" of=/dev/null bs=1 count=1',
                    "check",
                    path,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--running", action="store_true", help="同时核对当前容器挂载")
    args = parser.parse_args()
    try:
        config = json.load(sys.stdin)
        mounts = expected(config, Path(__file__).resolve().parents[1])
        if args.running:
            for role, items in mounts.items():
                if role not in {"migrate", "recover"}:
                    running(role, items)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"挂载检查失败，拒绝继续部署。{reason}", file=sys.stderr)
        return 1
    print(
        "持久目录、凭据权限和数据库卷检查通过"
        + ("，运行挂载一致" if args.running else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
