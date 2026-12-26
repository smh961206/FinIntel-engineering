"""将已提交的历史证据和最终清单依赖的本机日志存入仓库外的私有目录。"""

import argparse
import hashlib
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path

from poc03_closeout_audit import FINAL_EVIDENCE, ROOT

SCOPE = (
    "docs/history",
    "docs/development",
    "docs/adr",
    "poc/POC-03",
    "licenses",
    "scripts/poc03*",
    "THIRD_PARTY_NOTICES.md",
)
DEST = ROOT.parent / f"{ROOT.name}-evidence"


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def private_dir(dest: Path) -> None:
    if dest.is_symlink() or dest.resolve().is_relative_to(ROOT):
        raise ValueError("需要仓库外的独立目录")
    dest.mkdir(mode=0o700, exist_ok=True)
    if (
        not dest.is_dir()
        or dest.stat().st_uid != os.getuid()
        or dest.stat().st_mode & 0o077
    ):
        raise ValueError("目录必须为当前用户私有")


def append_logs(pack: zipfile.ZipFile) -> int:
    """只信任提交快照内最终清单点名的日志。读取一次，写入已校验的字节。"""
    count = 0
    for group in FINAL_EVIDENCE.values():
        for folder in group:
            if folder in pack.namelist():
                continue
            if not pack.getinfo(folder.rstrip("/") + "/").is_dir():
                raise ValueError("清单目录不完整")
            base = ROOT / folder
            manifest = pack.read(f"{folder}/MANIFEST.sha256").decode("utf-8")
            for row in manifest.splitlines():
                digest, _, name = row.partition("  ")
                path = base / name
                if not name.endswith(".log"):
                    continue
                if not path.is_relative_to(base) or path.resolve() != path:
                    raise ValueError("清单中的日志路径越界")
                key = path.relative_to(ROOT).as_posix()
                if key in pack.namelist():
                    continue
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("本机日志与原始清单不一致")
                pack.writestr(key, data)
                count += 1
    return count


def export(dest: Path) -> None:
    private_dir(dest)
    revision = git("rev-parse", "HEAD")
    archive = dest / f"{revision}.zip"
    manifest = archive.with_suffix(".sha256")
    if archive.exists() or manifest.exists():
        raise FileExistsError("此提交已有归档，请使用 verify 校验")
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        pack = Path(tmp) / archive.name
        git("archive", "--format=zip", f"--output={pack}", revision, "--", *SCOPE)
        with zipfile.ZipFile(pack, "a", compression=zipfile.ZIP_DEFLATED) as output:
            count = append_logs(output)
        checks = []
        with zipfile.ZipFile(pack) as source:
            for item in source.infolist():
                if item.is_dir():
                    continue
                checksum = hashlib.sha256(source.read(item)).hexdigest()
                checks.append(f"{checksum}  {item.filename}\n")
        index = pack.with_suffix(".sha256")
        index.write_text("".join(checks))
        verify(pack)
        for path in (pack, index):
            path.chmod(0o600)
            os.link(path, dest / path.name)
        print(f"归档 {archive}，{len(checks)} 个文件，含 {count} 个本机清单日志")


def verify(archive: Path, restore: Path | None = None) -> None:
    lines = archive.with_suffix(".sha256").read_text().splitlines()
    expected = {line[66:]: line[:64] for line in lines}
    if not lines or len(expected) != len(lines):
        raise ValueError("归档索引为空或路径重复")
    with zipfile.ZipFile(archive) as source:
        files = [item for item in source.infolist() if not item.is_dir()]
        if sorted(item.filename for item in files) != sorted(expected):
            raise ValueError("归档内容和索引不一致")
        for item in files:
            name = item.filename
            path = Path(name)
            if (
                ".." in path.parts
                or str(path) != name
                or not (
                    any(path.is_relative_to(p) for p in SCOPE)
                    or (
                        path.parent == Path("scripts") and path.name.startswith("poc03")
                    )
                )
            ):
                raise ValueError("归档路径越界")
            if hashlib.sha256(source.read(item)).hexdigest() != expected[name]:
                raise ValueError("归档校验失败")
        if restore is not None:
            if restore.resolve().is_relative_to(ROOT):
                raise ValueError("只能恢复至仓库外的新目录")
            restore.mkdir(mode=0o700)
            for item in files:
                path = restore / item.filename
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    output.write(source.read(item))
        print(f"已校验 {len(files)} 个文件")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("export", help="按 HEAD 生成只读快照")
    create.add_argument("--dest", type=Path, default=DEST)
    check = commands.add_parser("verify", help="逐文件核对，可选恢复到全新目录")
    check.add_argument("archive", type=Path)
    check.add_argument("--restore", type=Path)
    args = parser.parse_args()
    if args.command == "export":
        export(args.dest)
    else:
        verify(args.archive, args.restore)
