"""只读核验 2026-12-28 的分组审计。默认使用冻结台账，--current 对照当前计划与进度。"""

import argparse
import re
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from task_context import ROOT, read_plan

DEV = Path("docs/development")
AUDIT = DEV / "consistency-20261228"
BASELINE = Path("scripts/fixtures/consistency-20261228.yaml")
GROUPS = ("poc", "m0", "m1-live", "m1-work", "m2-m3", "m4-m5", "mob")
HEADER = ("任务", "状态", "实现与证据", "差异与处置", "仍需验收")
MARKDOWN = MarkdownIt().enable("table")


def current_tasks(root: Path) -> dict[str, str]:
    """复用任务入口的重复字段保护，另查列表里的重复 ID 和两份台账的差集。"""
    plan = read_plan(root / DEV / "backlog.yaml")["tasks"]
    progress = read_plan(root / DEV / "progress.yaml")["tasks"]
    result = {}
    for item in plan:
        key = item["id"]
        if key in result:
            raise ValueError(f"backlog.yaml 重复任务 {key}")
        result[key] = item["status"]
    if result.keys() != progress.keys():
        raise ValueError(
            f"计划与进度任务不一致 {sorted(result.keys() ^ progress.keys())}"
        )
    for key, status in result.items():
        if not status or status != progress[key]["status"]:
            raise ValueError(
                f"{key} 计划与进度状态不一致 {status} / {progress[key]['status']}"
            )
    return result


@lru_cache(maxsize=128)
def _line_count(path: Path) -> int:
    with path.open("rb") as stream:
        return sum(1 for _ in stream)


@lru_cache(maxsize=128)
def _anchors(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    headings = re.findall(r"^#{1,6} (.+)$", text, re.MULTILINE)
    return {
        re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
        for heading in headings
    } | set(re.findall(r'<a (?:id|name)="([^"]+)"', text))


def check_link(root: Path, source: Path, href: str) -> bool:
    """只认仓库内的相对路径，不访问网络。外链和纯页内跳转不计作仓库证据。"""
    url = urlsplit(href)
    if url.scheme or url.netloc or not url.path:
        return False
    path = Path(unquote(url.path))
    target = (source.parent / path).resolve()
    if path.is_absolute() or not target.is_relative_to(root) or not target.exists():
        raise ValueError(f"断链或越出仓库 {href}")
    fragment = unquote(url.fragment)
    line = re.fullmatch(r"L(\d+)(?:-L(\d+))?", fragment)
    if line and target.suffix in {".py", ".md", ".yaml", ".yml", ".ts", ".tsx", ".sh"}:
        start = int(line[1])
        end = int(line[2] or line[1])
        if not 1 <= start <= end <= _line_count(target):
            raise ValueError(f"行号越界 {href}")
    elif fragment and target.suffix == ".md" and fragment not in _anchors(target):
        raise ValueError(f"未找到 Markdown 锚点 {href}")
    return True


def _empty(cell: SyntaxTreeNode) -> bool:
    text = "".join(n.content for n in cell.walk() if n.type in {"text", "code_inline"})
    return text.strip(" \t—–-…").lower() in {"", "todo", "tbd", "n/a", "待补"}


def audit(root: Path, expected: dict[str, str]) -> list[str]:
    _anchors.cache_clear()
    _line_count.cache_clear()
    errors: list[str] = []
    seen: dict[str, str] = {}
    for group in GROUPS:
        source = root / AUDIT / f"{group}.md"
        if not source.is_file() or not source.resolve().is_relative_to(root):
            errors.append(f"缺少仓库内审计文件 {source.name}")
            continue
        text = source.read_text(encoding="utf-8")
        tree = SyntaxTreeNode(MARKDOWN.parse(text))
        lines = text.splitlines()
        found = False
        for table in (node for node in tree.children if node.type == "table"):
            rows = [node for node in table.walk() if node.type == "tr"]
            header = tuple(cell.children[0].content for cell in rows[0].children)
            if header != HEADER:
                continue
            found = True
            if len(rows) == 1:
                errors.append(f"{source.name} 审计表无任务")
            for row in rows[1:]:
                cells = row.children
                key, status = (cell.children[0].content for cell in cells[:2])
                assert row.map is not None
                location = f"{source.name}:{row.map[0] + 1}"
                # GFM 会截去多出的列，避免漏查最后一个链接。
                raw = lines[row.map[0]].strip().removeprefix("|").removesuffix("|")
                if len(re.split(r"(?<!\\)\|", raw)) != len(HEADER):
                    errors.append(f"{location} {key} 列数不符")
                if key in seen:
                    errors.append(f"{location} 重复任务 {key}，首次见 {seen[key]}")
                seen.setdefault(key, location)
                if key not in expected:
                    errors.append(f"{location} 未登记任务 {key!r}，首列须为纯 ID")
                elif status != expected[key]:
                    errors.append(
                        f"{location} {key} 状态 {status!r} 应为 {expected[key]}"
                    )
                for column, cell in zip(HEADER[2:], cells[2:], strict=True):
                    if _empty(cell):
                        errors.append(f"{location} {key}「{column}」为空")
                linked = False
                for node in row.walk():
                    if node.type != "link":
                        continue
                    try:
                        if check_link(root, source, str(node.attrGet("href"))):
                            linked = True
                    except (ValueError, OSError, RuntimeError) as exc:
                        errors.append(f"{location} {key} {exc}")
                if not linked:
                    errors.append(f"{location} {key} 缺少有效的仓库相对链接")
        if not found:
            errors.append(f"{source.name} 缺少指定表头或 Markdown 分隔行")
    missing = sorted(expected.keys() - seen.keys())
    if missing:
        errors.append(f"漏项 {len(missing)} 个 " + "、".join(missing))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--current", action="store_true", help="用当前 backlog 和 progress 代替冻结基线"
    )
    args = parser.parse_args(argv)
    try:
        if args.current:
            label, expected = "当前台账", current_tasks(ROOT)
        else:
            baseline = read_plan(ROOT / BASELINE)
            label, expected = f"基线 {baseline['revision'][:8]}", baseline["tasks"]
        if not isinstance(expected, dict) or not expected:
            raise ValueError("缺少任务台账")
        errors = audit(ROOT, expected)
    except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as exc:
        print(f"审计输入无效 {exc}", file=sys.stderr)
        return 1
    if errors:
        print(f"{label} 校验失败", *errors, sep="\n", file=sys.stderr)
        return 1
    print(f"{label} 校验通过，{len(GROUPS)} 份审计表覆盖 {len(expected)} 项任务")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
