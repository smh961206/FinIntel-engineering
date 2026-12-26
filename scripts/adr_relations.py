"""核对已登记的 ADR 变更，按编号查询上游、下游及一般引用。"""

import argparse
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ADR_DIR = Path(__file__).resolve().parents[1] / "docs" / "adr"
ADR = r"ADR-\d{3}"
LINK = rf"\[({ADR})\]\(\1\.md\)"
ROW = re.compile(
    rf"\| {LINK} \| \[({ADR})\]\(\2\.md\) \| (明确替代|局部修订) \| ([^|]+) \|"
)
MENTIONS = re.compile(r"ADR-\d{3}(?!\d)(?:[、～~至]\s*(?:ADR-)?\d{3}(?!\d))*")


@dataclass(frozen=True)
class Change:
    original: str
    successor: str
    kind: str
    scope: str


def references(text: str) -> set[str]:
    """识别 ADR-123、124 和 ADR-123～126，不把普通三位数字算作编号。"""
    numbers: set[int] = set()
    for mention in MENTIONS.findall(text):
        previous = 0
        for separator, digits in re.findall(
            r"([、～~至]?)\s*(?:ADR-)?(\d{3})", mention
        ):
            current = int(digits)
            if previous and separator in ("～", "~", "至"):
                numbers.update(range(previous, current))
            numbers.add(current)
            previous = current
    return {f"ADR-{number:03}" for number in numbers}


def read_changes(directory: Path) -> Iterator[Change]:
    for n, row in enumerate(
        (directory / "relations.md").read_text().splitlines(), start=1
    ):
        if not row.startswith("|") or row.startswith(("| 原决定 ", "|---")):
            continue
        match = ROW.fullmatch(row)
        if not match or not match[4].strip():
            raise ValueError(f"relations.md 第 {n} 行的编号、链接或范围格式错误")
        yield Change(*match.groups())


def check(directory: Path) -> tuple[list[Change], dict[str, set[str]]]:
    index = (directory / "README.md").read_text()
    statuses = dict(
        re.findall(rf"^\| {LINK} \| .+ \| ([\w-]+) \|$", index, re.MULTILINE)
    )
    references_by_id: dict[str, set[str]] = {}
    required: dict[tuple[str, str], str] = {}
    for path in sorted(directory.glob("ADR-*.md")):
        key = path.stem
        body = path.read_text()
        references_by_id[key] = references(body) - {key}
        state = re.search(r"^- 状态：([\w-]+)", body, re.MULTILINE)
        if key not in statuses or not state:
            raise ValueError(f"{key} 缺少状态或索引")
        status = statuses[key]
        if "_by_ADR-" in state[1] and state[1] != status:
            raise ValueError(f"{key} 的正文和索引修订状态不一致")
        if "_by_ADR-" in status:
            kind = "明确替代" if status.startswith("superseded_by_") else "局部修订"
            for successor in re.findall(ADR, status):
                required[key, successor] = kind

    changes = list(read_changes(directory))
    seen: set[tuple[str, str]] = set()
    for change in changes:
        old, new = change.original, change.successor
        if old not in references_by_id or new not in references_by_id:
            raise ValueError(f"{old} → {new} 对应正文缺失")
        if old >= new or (old, new) in seen:
            raise ValueError(f"{old} → {new} 关系方向错误或重复")
        if new not in references_by_id[old] and old not in references_by_id[new]:
            raise ValueError(f"{old} → {new} 缺少正文交叉引用")
        if required.pop((old, new), change.kind) != change.kind:
            raise ValueError(f"{old} → {new} 关系与状态不符")
        seen.add((old, new))
    if required:
        raise ValueError(f"未登记明确的状态变更 {sorted(required)}")
    return changes, references_by_id


def lookup(key: str, changes: list[Change], refs: dict[str, set[str]]) -> Iterator[str]:
    if key not in refs:
        raise ValueError(f"没有找到 {key}")
    related = refs[key].intersection(refs) | {
        other for other, ids in refs.items() if key in ids
    }
    for change in changes:
        old, new = change.original, change.successor
        if key in (old, new):
            related.difference_update((old, new))
            yield f"{old} → {new}　{change.kind}　{change.scope}"
    yield "一般引用（双向）　" + ("、".join(sorted(related)) or "无")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="核对关系表")
    action.add_argument("decision", nargs="?", help="例如 ADR-281")
    args = parser.parse_args()
    try:
        changes, refs = check(ADR_DIR)
        if args.check:
            print(f"已核对 {len(refs)} 条 ADR、{len(changes)} 对替代与修订关系")
        else:
            print(*lookup(args.decision, changes, refs), sep="\n")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
