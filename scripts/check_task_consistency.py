"""只读核验 2026-12-28 的分组审计。默认使用冻结台账，--current 对照当前计划与进度。"""

import argparse
import re
import sys
import unicodedata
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


def _text(node: SyntaxTreeNode) -> str:
    return "".join(n.content for n in node.walk() if n.type in {"text", "code_inline"})


@lru_cache(maxsize=128)
def _anchors(path: Path) -> set[str]:
    # 仅解析实际标题和显式锚点，代码示例中的同名字符串不构成跳转目标。
    tree = SyntaxTreeNode(MARKDOWN.parse(path.read_text(encoding="utf-8")))
    anchors: set[str] = set()
    for node in tree.walk():
        if node.type == "heading":
            slug = re.sub(r"[^\w -]", "", _text(node).lower()).replace(" ", "-")
            name = slug
            suffix = 0
            while name in anchors:
                suffix += 1
                name = f"{slug}-{suffix}"
            anchors.add(name)
        elif node.type in {"html_inline", "html_block"} and (
            match := re.match(r"""<a\s+(?:id|name)=["']([^"']+)["']""", node.content)
        ):
            anchors.add(match[1])
    return anchors


@lru_cache(maxsize=2)
def _task_lines(path: Path) -> dict[str, range]:
    """用 YAML 节点位置区分相邻任务，不能用正文中提及的依赖 ID 代替归属。"""
    doc = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    if not isinstance(doc, yaml.MappingNode):
        raise TypeError(f"{path.name} 缺少任务映射")
    tasks = next((value for key, value in doc.value if key.value == "tasks"), None)
    if isinstance(tasks, yaml.MappingNode):
        return {
            key.value: range(
                key.start_mark.line + 1,
                max(key.start_mark.line + 1, item.end_mark.line) + 1,
            )
            for key, item in tasks.value
        }
    if isinstance(tasks, yaml.SequenceNode):
        return {
            value.value: range(
                item.start_mark.line + 1,
                max(item.start_mark.line + 1, item.end_mark.line) + 1,
            )
            for item in tasks.value
            if isinstance(item, yaml.MappingNode)
            for key, value in item.value
            if key.value == "id"
        }
    raise ValueError(f"{path.name} 任务结构无效")


def check_link(root: Path, source: Path, href: str, *, current_label: str = "") -> bool:
    """只认仓库内的相对路径，不访问网络。外链和纯页内跳转不计作仓库证据。"""
    url = urlsplit(href)
    if url.scheme or url.netloc:
        return False
    if not url.path:
        if url.fragment and unquote(url.fragment) not in _anchors(source):
            raise ValueError(f"未找到 Markdown 锚点 {href}")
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
        if current_label and target in {
            root / DEV / "progress.yaml",
            root / DEV / "backlog.yaml",
        }:
            # 只对当前核验中明示的任务归属作判断。汇总、前置、历史引用不按所在行猜测。
            ids = re.findall(
                r"(?<![A-Za-z0-9-])[A-Z0-9]+-[A-Z0-9]+(?![A-Za-z0-9-])", current_label
            )
            if (
                len(ids) == 1
                and (scope := _task_lines(target).get(ids[0]))
                and (start not in scope or end not in scope)
            ):
                raise ValueError(
                    f"{ids[0]} 行号已偏离该任务 {href}，建议改用文件链接和任务 ID"
                )
    elif fragment and target.suffix == ".md" and fragment not in _anchors(target):
        raise ValueError(f"未找到 Markdown 锚点 {href}")
    return True


def _visible(node: SyntaxTreeNode) -> str:
    return "".join(c for c in _text(node) if unicodedata.category(c) != "Cf").strip()


def audit(root: Path, expected: dict[str, str], *, current: bool = False) -> list[str]:
    root = root.resolve()
    _anchors.cache_clear()
    _line_count.cache_clear()
    _task_lines.cache_clear()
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
        linked: set[int] = set()
        # 表格与导语使用相同校验。只有当前行可见的本地链接可作为该行证据。
        for block in tree.walk():
            if block.type != "inline" or not block.map:
                continue
            for node in block.walk():
                if node.type != "link":
                    continue
                label = _visible(node)
                try:
                    local = check_link(
                        root,
                        source,
                        str(node.attrGet("href")),
                        current_label=label if current else "",
                    )
                    if local and label:
                        linked.add(block.map[0])
                except (ValueError, OSError, RuntimeError) as exc:
                    errors.append(f"{source.name}:{block.map[0] + 1} {exc}")
        for table in tree.walk():
            if table.type == "paragraph" and table.map:
                # 空行会截断表格，后续任务行降为普通段落，不能静默跳过重复任务。
                for number, raw in enumerate(
                    table.children[0].content.splitlines(), table.map[0] + 1
                ):
                    fields = raw.strip().removeprefix("|").split("|")
                    if len(fields) >= len(HEADER) and fields[0].strip() in expected:
                        errors.append(
                            f"{source.name}:{number} 任务 {fields[0].strip()} 在审计表外"
                        )
            if table.type != "table":
                continue
            rows = [node for node in table.walk() if node.type == "tr"]
            header = tuple(cell.children[0].content for cell in rows[0].children)
            if header != HEADER:
                if header[:2] == HEADER[:2] or any(
                    row.children[0].children[0].content in expected for row in rows[1:]
                ):
                    errors.append(f"{source.name} 任务表头不符 {header}")
                continue
            found = True
            if len(rows) == 1:
                errors.append(f"{source.name} 审计表无任务")
            for row in rows[1:]:
                cells = row.children
                key, status = (cell.children[0].content for cell in cells[:2])
                # 同一任务可保留冻结状态和后续进度，两个入口分别严格比对。
                transition = re.fullmatch(r"([a-z_]+) → ([a-z_]+)", status)
                if transition:
                    status = transition.group(2 if current else 1)
                assert row.map is not None
                location = f"{source.name}:{row.map[0] + 1}"
                # GFM 会截去多出的列，避免漏查最后一个链接。
                raw = (
                    lines[row.map[0]]
                    .lstrip(" >\t")
                    .rstrip()
                    .removeprefix("|")
                    .removesuffix("|")
                )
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
                    if _visible(cell).strip(" —–-…").lower() in {
                        "",
                        "todo",
                        "tbd",
                        "n/a",
                        "待补",
                    }:
                        errors.append(f"{location} {key}「{column}」为空")
                if row.map[0] not in linked:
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
        errors = audit(ROOT, expected, current=args.current)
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
