"""离线审查 Git 快照中的模块引用、相同文件和体积趋势，不改动工作区。"""

from __future__ import annotations

import argparse
import ast
import json
import os
import posixpath
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PY = "backend/src/"
WEB = "apps/web/src/"
TS_IMPORT = re.compile(r"""\b(?:from\s*|import\s*\(?\s*|require\s*\(\s*)["'](\.[^"']+)["']""")
ENTRIES = {
    "Makefile",
    "compose.yaml",
    "backend/pyproject.toml",
    "apps/web/index.html",
    "apps/web/package.json",
}
SOURCE_DIRS = (
    PY,
    "backend/tests/",
    "backend/alembic/",
    "apps/web/",
    "scripts/",
    "deploy/",
    ".github/workflows/",
)
type Tree = dict[str, tuple[str, int]]


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        input=data,
        check=True,
        stdout=subprocess.PIPE,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    ).stdout


def tree(root: Path, commit: str) -> Tree:
    files = {}
    for row in git(root, "ls-tree", "-rlz", commit).split(b"\0"):
        if not row:
            continue
        info, path = row.split(b"\t", 1)
        mode, _, oid, size = info.split()
        if mode.startswith(b"100"):
            files[os.fsdecode(path)] = oid.decode(), int(size)
    return files


def history(root: Path, ref: str, count: int) -> tuple[list[dict[str, Any]], Tree]:
    head = (
        git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    )
    commits = git(root, "rev-list", "--first-parent", "-n", str(count), head).decode().splitlines()
    rows: list[dict[str, Any]] = []
    for commit in reversed(commits):
        files = tree(root, commit)
        rows.append(
            {
                "commit": commit[:12],
                "files": len(files),
                "bytes": sum(size for _, size in files.values()),
                "docs_bytes": sum(
                    size for path, (_, size) in files.items() if path.startswith("docs/")
                ),
                "markdown_bytes": sum(
                    size for path, (_, size) in files.items() if path.endswith(".md")
                ),
            }
        )
    return rows, files


def evidence(path: str) -> bool:
    return "/evidence/" in path or path.startswith(
        ("docs/history/", "docs/development/supply-chain/reports/")
    )


def duplicates(files: Tree) -> list[list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for path, (oid, size) in files.items():
        if size and not evidence(path) and not path.endswith("/.gitkeep"):
            groups[oid].append(path)
    return [paths for paths in groups.values() if len(paths) > 1]


def inputs(root: Path, files: Tree) -> dict[str, str]:
    """仅读代码与构建入口。按 blob ID 读取所选提交，不跟随工作区链接。"""
    paths = [
        p
        for p in files
        if p in ENTRIES
        or (
            p.startswith(SOURCE_DIRS)
            and p.endswith((".py", ".ts", ".tsx", ".mjs", ".sh", ".yaml", ".yml", ".Dockerfile"))
            and not p.endswith((".d.ts", "pnpm-lock.yaml"))
            and not {"secrets", "data", "node_modules"}.intersection(p.split("/"))
            and not evidence(p)
        )
    ]
    ids = b"".join(files[p][0].encode() + b"\n" for p in paths)
    raw = git(root, "cat-file", "--batch", data=ids)
    pos = 0
    result = {}
    for path in paths:
        end = raw.index(b"\n", pos)
        oid, size = files[path]
        if raw[pos:end] != f"{oid} blob {size}".encode():
            raise ValueError(f"快照对象无法读取 {path}")
        pos = end + 1
        result[path] = raw[pos : pos + size].decode()
        pos += size + 1
    return result


def py_imports(path: str, text: str) -> set[str]:
    package = path.removeprefix(PY).split("/")[:-1]
    names: set[str] = set()
    for node in ast.walk(ast.parse(text, filename=path)):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*prefix, node.module or ""]).rstrip(".")
            names.add(module)
            names.update(f"{module}.{a.name}" for a in node.names)
    return names


def reachable(graph: dict[str, set[str]], roots: set[str]) -> set[str]:
    seen = set()
    todo = list(roots)
    while todo:
        item = todo.pop()
        if item not in seen:
            seen.add(item)
            todo.extend(graph.get(item, set()))
    return seen


def modules(files: Tree, sources: dict[str, str]) -> dict[str, list[str]]:
    python = {
        p.removeprefix(PY)[:-3].removesuffix("/__init__").replace("/", "."): p
        for p in sources
        if p.startswith(PY) and p.endswith(".py")
    }
    graph: dict[str, set[str]] = defaultdict(set)
    roots, tests, candidates, missing = set(), set(), set(), set()
    for path, source in sources.items():
        if path.startswith("backend/tests/") or ".test." in path or "/src/test/" in path:
            tests.add(path)
        elif not path.startswith((WEB, PY)) or "__name__ ==" in source:
            roots.add(path)
        elif not path.endswith(("/__init__.py", "/schema.ts", ".generated.ts")):
            candidates.add(path)
        names = py_imports(path, source) if path.endswith(".py") else set()
        names.update(re.findall(r"""["'\s](finintel\.[\w.]+)""", source))
        for name in names:
            if name in python:
                while name:
                    if name in python:
                        graph[path].add(python[name])
                    name = name.rpartition(".")[0]
        if path.startswith("apps/web/") and not path.endswith(".py"):
            for spec in TS_IMPORT.findall(source):
                base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
                for suffix in ("", ".tsx", ".ts", ".js", "/index.tsx", "/index.ts"):
                    if base + suffix in files:
                        graph[path].add(base + suffix)
                        break
                else:
                    missing.add(f"{path} → {spec}")
            if not path.startswith(WEB):
                graph[path].update(
                    "apps/web/" + p for p in re.findall(r"""["']/?(src/[^"']+\.tsx?)["']""", source)
                )
    outside = candidates - reachable(graph, roots)
    tested = reachable(graph, tests)
    return {
        "unreachable": sorted(outside - tested),
        "test_only": sorted(outside & tested),
        "missing_web_imports": sorted(missing),
    }


def audit(root: Path, ref: str, count: int, since: str | None = None) -> dict[str, Any]:
    if count < 1:
        raise ValueError("至少需要一个提交")
    rows, files = history(root, ref, count)
    findings: dict[str, list[Any]] = {
        "duplicates": duplicates(files),
        **modules(files, inputs(root, files)),
    }
    base = None
    if since is not None:
        previous = audit(root, since, 1)
        base = previous["history"][0]["commit"]
        for key, entries in findings.items():
            findings[key] = [item for item in entries if item not in previous[key]]
    return {
        "shallow": git(root, "rev-parse", "--is-shallow-repository").strip() == b"true",
        "history": rows,
        "since": base,
        **findings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD", help="目标提交，默认 HEAD")
    parser.add_argument("--history", type=int, default=5, help="首父链快照数，默认 5")
    parser.add_argument("--since", help="仅报告相对指定本地提交新增的候选，不影响体积趋势")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args()
    if args.history < 1:
        parser.error("--history 至少为 1")
    report = audit(ROOT, args.ref, args.history, args.since)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print("提交          文件数  文件总字节  docs 字节  全仓 Markdown 字节")
    for row in report["history"]:
        print("{commit} {files:6} {bytes:11} {docs_bytes:10} {markdown_bytes:12}".format(**row))
    if report["shallow"]:
        print("浅克隆，仅统计本地可见提交。")
    if len(report["history"]) == 1:
        print("只有一个快照，无法计算增减。")
    else:
        first, last = report["history"][0], report["history"][-1]
        for label, key in [
            ("全仓", "bytes"),
            ("docs", "docs_bytes"),
            ("Markdown", "markdown_bytes"),
        ]:
            print(f"{label} 增减 {last[key] - first[key]:+d} 字节")
    if report["since"]:
        print(f"只列出相对 {report['since']} 新增的候选。")
    print("以下为复核候选，请核对动态装配、脚本和独立发布边界。")
    for label, key in [
        ("重复文件组", "duplicates"),
        ("未找到入口", "unreachable"),
        ("仅测试可达", "test_only"),
        ("未解析 Web 相对引用", "missing_web_imports"),
    ]:
        print(f"{label}（{len(report[key])}）")
        for entry in report[key]:
            print("  ", " = ".join(entry) if isinstance(entry, list) else entry)


if __name__ == "__main__":
    main()
