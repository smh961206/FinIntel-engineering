"""M0-03 · 本机 API / Web 独立发布只读核验。只接受已脱敏的现场快照。

仅核对文件和提供的观察值。不会调用 Docker、切换实例、修改网络或代替录制门禁。
同一发布进程应在 release_lock() 中采样并调用 verify()，切换前后重新采样。
离线 CLI 仅复核落盘证据，锁内不复用其他进程已持有的锁。

  python scripts/check_release_files.py api before 包目录 回退包目录 现场.json
  python scripts/check_release_files.py api after 包目录 回退包目录 现场.json --expect 前次指纹

现场 JSON 由发布人独立采集。instances 沿用 before.json 的九服务摘要，
各服务按序为容器标识、镜像摘要、带时区的启动时间、十进制重启次数字符串和挂载摘要。
mount 为目标只读绑定（Source、Destination、Type、RW），files 为容器内全量相对路径
到 SHA256 的映射。Web 还需 network，其 original、observed 是原始及当前地址:端口列表，
lan_present 指原私网地址是否在机，external_clients 为当前非回环连接数。
前后均保留原始绑定记录，只有明确授权后可追加 --allow-loopback。
指纹由规范化内容计算，不等同于 manifest.json 文件摘要，首轮需另核对批准的版本。
before 退出 0 仅表示文件证据一致，2 表示已运行或内容重复，3 表示阻断。
after 与 restored 必须给出已核准的指纹。只有还原演练/实际回退后才能用 restored。
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Any

from check_live_recovery import OTHER_SERVICES

LOCK = Path("/private/tmp/finintel-demo-deploy.lock")
TARGETS = {"api": ("api/src", "/app/src"), "web": ("apps/web/dist", "/usr/share/nginx/html")}
DIGEST = re.compile("[a-f0-9]{64}")
LOOPBACK = "127.0.0.1:8080"
PRIVATE = tuple(IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
type Json = dict[str, Any]


class Refused(ValueError):
    """可安全显示的固定说明，禁止拼接现场内容或文件名。"""


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise Refused(reason)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def unique(pairs: list[tuple[str, Any]]) -> Json:
    result: Json = {}
    for key, value in pairs:
        require(key not in result, "证据字段重复")
        result[key] = value
    return result


def file_stamp(info: os.stat_result) -> tuple[int, ...]:
    # 读取本身会改变访问时间。只比较身份、内容和元数据变更标记。
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def identity(path: Path) -> os.stat_result:
    require(path.is_absolute() and path.resolve(strict=True) == path, "路径必须独立且无别名")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "拒绝链接或特殊文件")
    return info


@contextmanager
def release_lock() -> Iterator[None]:
    """只打开既有本机锁。拒绝占用、替换、外部可写或不属于本用户的锁。"""
    before = identity(LOCK)
    require(before.st_uid == os.geteuid() and not before.st_mode & 0o022, "发布锁归属异常")
    with os.fdopen(os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("已有发布持锁") from exc
        require(os.path.samestat(os.fstat(fp.fileno()), before), "发布锁已变化")
        require(file_stamp(identity(LOCK)) == file_stamp(before), "发布锁已变化")
        yield
        require(file_stamp(identity(LOCK)) == file_stamp(before), "发布锁已变化")


def read(path: Path) -> bytes:
    before = identity(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
        require(os.path.samestat(os.fstat(fp.fileno()), before), "读取前文件已替换")
        data = fp.read()
        require(
            file_stamp(os.fstat(fp.fileno())) == file_stamp(before) == file_stamp(identity(path)),
            "读取期间文件变化",
        )
        return data


def load(path: Path) -> Json:
    data = json.loads(read(path), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise Refused("证据不是对象")
    return data


def fail_scan(error: OSError) -> None:
    raise error


def files(root: Path, service: str) -> dict[str, str]:
    require(root.resolve(strict=True) == root and root.is_dir(), "挂载目录异常")
    result: dict[str, str] = {}
    for directory, _, names in root.walk(on_error=fail_scan):
        for name in names:
            path = directory / name
            key = path.relative_to(root).as_posix()
            if service == "api":
                allowed = key.startswith("finintel/") and key.endswith(".py")
            else:
                allowed = key == "index.html" or (
                    key.startswith("assets/")
                    and key.endswith((".css", ".js", ".map", ".woff2", ".svg", ".png", ".webp"))
                )
            require(allowed and not path.is_symlink(), "发布包含非预期文件")
            result[key] = digest(read(path))
    entry = "finintel/entrypoints/auth_api.py" if service == "api" else "index.html"
    require(entry in result, "缺少服务入口")
    return result


def snapshot(package: Path, service: str) -> tuple[Path, dict[str, str]]:
    prefix, _ = TARGETS[service]
    source = package / "snapshot" / prefix
    manifest = load(package / "manifest.json")
    expected = {
        k.removeprefix(prefix + "/"): v for k, v in manifest.items() if k.startswith(prefix + "/")
    }
    actual = files(source, service)
    require(actual == expected, "包文件和清单不一致")
    return source, actual


def web_ports(network: Json, allow_loopback: bool) -> tuple[list[str], list[str]]:
    """original / observed 为原绑定和当前绑定，格式为地址:8080 的列表。

    lan_present 为原 LAN 地址当前是否在机，external_clients 为非回环客户端数。
    仅原地址已缺失、客户端确认为零、明确授权三者齐备时可只保留原回环。
    """
    require(
        isinstance(network["original"], list) and isinstance(network["observed"], list),
        "绑定证据无效",
    )
    original = sorted(network["original"])
    require(original == [LOOPBACK] or (len(original) == 2 and LOOPBACK in original), "原绑定异常")
    clients = network["external_clients"]
    require(type(clients) is int and clients >= 0, "客户端状态不明")
    if len(original) == 1:
        require(clients == 0, "回环存在未知客户端")
        return original, original
    other = next((p for p in original if p != LOOPBACK), "")
    address, _, port = other.partition(":")
    require(port == "8080" and any(IPv4Address(address) in net for net in PRIVATE), "非原私网绑定")
    present = network["lan_present"]
    require(type(present) is bool, "地址状态不明")
    if present:
        return original, original
    require(allow_loopback and clients == 0, "原地址缺失，不能确认可保留回环")
    return original, [LOOPBACK]


def inventory(rows: Json) -> None:
    require(rows.keys() == OTHER_SERVICES | {"collector"}, "实例集合不完整")
    ids = set()
    for row in rows.values():
        require(isinstance(row, list) and len(row) == 5, "实例摘要结构不符")
        cid, image, started, restarts, mounts = row
        require(bool(DIGEST.fullmatch(cid) and DIGEST.fullmatch(mounts)), "实例或挂载摘要不完整")
        require(bool(re.fullmatch("sha256:[0-9a-f]{64}", image)), "镜像摘要不完整")
        require(
            datetime.fromisoformat(started).tzinfo is not None and restarts.isdecimal(),
            "启动记录异常",
        )
        ids.add(cid)
    require(len(ids) == len(rows), "实例身份重复")


def stamps(service: str, package: Path, previous: Path) -> dict[Path, tuple[int, ...]]:
    """发现扫描期间已读文件、清单或目录被改写、增删或换名。只扫描目标子树。"""
    paths = [
        package / name
        for name in (
            "before.json",
            "before-manifest.json",
            f"{service}.overlay.json",
            f"{service}.rollback.json",
        )
    ]
    if service == "web" and (package / "web.loopback.yaml").exists():
        paths.append(package / "web.loopback.yaml")
    for root in (package, previous):
        paths.extend((root / "manifest.json", root / "revision"))
        source = root / "snapshot" / TARGETS[service][0]
        require(source.resolve(strict=True) == source and source.is_dir(), "挂载目录异常")
        for directory, _, names in source.walk(on_error=fail_scan):
            paths.append(directory)
            paths.extend(directory / name for name in names)
    return {path: file_stamp(path.lstat()) for path in paths}


def verify(
    service: str,
    phase: str,
    package: Path,
    previous: Path,
    observed: Json,
    *,
    expect: str | None = None,
    allow_loopback: bool = False,
) -> Json:
    require(service in TARGETS and phase in ("before", "after", "restored"), "服务或阶段不支持")
    require(
        not package.is_relative_to(previous) and not previous.is_relative_to(package),
        "发布目录重叠",
    )
    target = TARGETS[service][1]
    initial = stamps(service, package, previous)
    new, candidate = snapshot(package, service)
    old, rollback = snapshot(previous, service)
    require(load(package / "before-manifest.json")[service] == rollback, "回退包与原始记录不一致")
    for name, source in (("overlay", new), ("rollback", old)):
        bind = {"source": str(source), "target": target, "type": "bind", "read_only": True}
        overlay = load(package / f"{service}.{name}.json")
        require(
            canonical(overlay) == canonical({"services": {service: {"volumes": [bind]}}}),
            "挂载配置非定向只读或回退方向错误",
        )
    prior = load(package / "before.json")
    live = observed["instances"]
    inventory(prior)
    inventory(live)
    require(
        prior.keys() == live.keys() and all(prior[k] == live[k] for k in prior if k != service),
        "其他实例发生漂移",
    )
    mount = observed["mount"]
    require(
        mount["Destination"] == target and mount["Type"] == "bind" and mount["RW"] is False,
        "现场挂载不是目标只读绑定",
    )
    actual = mount["Source"]
    require(actual in (str(old), str(new)), "现场挂载已漂移")
    on_candidate = actual == str(new)
    require(
        observed["files"] == (candidate if on_candidate else rollback), "容器内文件与挂载不一致"
    )
    require(live[service][1] == prior[service][1], "目标镜像漂移")
    original: list[str] = []
    desired: list[str] = []
    if service == "web":
        # 单独更新静态包时，旧标签页仍可能按内容哈希请求此前的分块。
        require(
            all(
                candidate.get(key) == value
                for key, value in rollback.items()
                if re.fullmatch(r"assets/[a-zA-Z0-9_.-]+-[a-zA-Z0-9_-]{8}\.(?:js|css)", key)
            ),
            "旧版脚本或样式缺失、同名内容变化",
        )
        original, desired = web_ports(observed["network"], allow_loopback)
        ports = original if phase == "before" and not on_candidate else desired
        require(sorted(observed["network"]["observed"]) == ports, "现场绑定发生漂移")
        if original != desired:
            require(
                read(package / "web.loopback.yaml")
                == b'services:\n  web:\n    ports: !override\n      - "127.0.0.1:8080:8080"\n',
                "回环配置不匹配",
            )
    versions = []
    for root in (package, previous):
        version = read(root / "revision").decode("ascii").strip()
        require(bool(re.fullmatch("[0-9a-f]{7,40}", version)), "版本标记无效")
        versions.append(version)
    seal = digest(
        canonical(
            [service, versions, str(new), candidate, str(old), rollback, prior, original, desired]
        )
    )
    require(
        (phase == "before" and expect is None) or seal == expect, "未提供已核准的指纹或证据发生漂移"
    )
    if phase == "before" and not on_candidate:
        require(live == prior, "目标实例发生漂移")
    else:
        require(
            live[service][0] != prior[service][0]
            and live[service][3] == "0"
            and datetime.fromisoformat(live[service][2])
            > datetime.fromisoformat(prior[service][2]),
            "没有独立替换证据或发生重启",
        )
        require(
            (live[service][4] != prior[service][4]) == on_candidate, "实际挂载摘要与切换方向不符"
        )
        require(on_candidate == (phase != "restored"), "现场挂载与核验阶段相反")
    require(initial == stamps(service, package, previous), "核验期间发布文件或回退证据已变化")
    duplicate = (on_candidate and phase == "before") or candidate == rollback
    require(phase == "before" or not duplicate, "新旧内容相同，不能证明更新")
    return {
        "service": service,
        "phase": phase,
        "seal": seal,
        "candidate_revision": versions[0],
        "rollback_revision": versions[1],
        "candidate_sha256": digest(canonical(candidate)),
        "rollback_sha256": digest(canonical(rollback)),
        "duplicate": duplicate,
        "candidate_files": len(candidate),
        "rollback_files": len(rollback),
        "changed": sum(
            candidate.get(k) != rollback.get(k) for k in candidate.keys() | rollback.keys()
        ),
        "loopback_only": desired == [LOOPBACK],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("service", choices=TARGETS)
    parser.add_argument("phase", choices=["before", "after", "restored"])
    parser.add_argument("package", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("observed", type=Path)
    parser.add_argument("--expect")
    parser.add_argument("--allow-loopback", action="store_true", help="仅限已单独授权的回环方案")
    args = parser.parse_args(argv)
    args.observed = args.observed.absolute()
    try:
        with release_lock():
            evidence_stamp = file_stamp(identity(args.observed))
            result = verify(
                args.service,
                args.phase,
                args.package.absolute(),
                args.previous.absolute(),
                load(args.observed),
                expect=args.expect,
                allow_loopback=args.allow_loopback,
            )
            require(evidence_stamp == file_stamp(identity(args.observed)), "核验期间现场证据已变化")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        print(
            str(exc) if isinstance(exc, Refused) else "核验失败，文件、锁或现场证据无效",
            file=sys.stderr,
        )
        return 3
    print(json.dumps(result, sort_keys=True))
    return 2 if result["duplicate"] else 0


if __name__ == "__main__":
    sys.exit(main())
