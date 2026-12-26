"""按讨论编号校验需求、主责增量与发布依赖。"""

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
COUNTS = (4, 10, 12, 16, 21, 17, 20, 24, 24, 24, 24, 24, 24, 24, 24, 24, 18)
FILES = {
    "workbench": range(1, 6),
    "content": range(6, 11),
    "research": range(11, 15),
    "operations": range(15, 18),
}


@dataclass(frozen=True)
class Decision:
    source: str
    text: str
    status: str
    related: str
    owner: str
    ui: str


def ownership(plan: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    tasks = {t["id"]: t for t in plan}
    included: set[str] = set()
    pending = ["M5-04"]
    while pending:
        key = pending.pop()
        if key not in included:
            included.add(key)
            pending.extend(tasks[key]["depends_on"])
    owners: dict[str, tuple[str, str]] = {}
    for task in plan:
        if "decisions" not in task:
            continue
        key = task["id"]
        if key not in included:
            raise ValueError(f"{key} 不在发布依赖中")
        (ui,) = task["acceptance"]
        if not re.fullmatch(r"UI-\d{3}", ui):
            raise ValueError(f"{key} 缺少 UI 验收编号")
        for token in task["decisions"].split():
            match = re.fullmatch(r"(\d{2}):(\d{2})(?:-(\d{2}))?", token)
            if not match:
                raise ValueError(f"{key} 编号范围无效 {token}")
            group, start, end = match.groups()
            if end and end < start:
                raise ValueError(f"{key} 编号范围逆序 {token}")
            for index in range(int(start), int(end or start) + 1):
                code = f"D{group}-{index:02d}"
                if code in owners:
                    raise ValueError(f"{code} 主责重复 {owners[code][0]} {key}")
                owners[code] = (key, ui)
    return owners


def load_decisions(plan: list[dict[str, Any]]) -> dict[str, Decision]:
    owners = ownership(plan)
    known = {t["id"] for t in plan}
    result = {}
    for name, rounds in FILES.items():
        source = f"docs/product/confirmed/{name}.md"
        expected = [
            f"D{group:02d}-{index:02d}"
            for group in rounds
            for index in range(1, COUNTS[group - 1] + 1)
        ]
        actual = []
        for line in (ROOT / source).read_text(encoding="utf-8").splitlines():
            if not line.startswith("| D"):
                continue
            code, text, status, related = (
                x.strip() for x in line.strip("|").split("|")
            )
            actual.append(code)
            if not text or status not in {"已实现", "需重构", "未实现"}:
                raise ValueError(f"{source} {code} 正文或状态无效")
            if missing := set(related.split("、")) - known:
                raise ValueError(f"{code} 未登记关联任务 {missing}")
            if code not in owners:
                raise ValueError(f"{code} 缺失主责")
            result[code] = Decision(source, text, status, related, *owners[code])
        if actual != expected:
            raise ValueError(
                f"{source} 编号重复、缺失或顺序错误 {Counter(expected) - Counter(actual)} {Counter(actual) - Counter(expected)}"
            )
    if extra := owners.keys() - result.keys():
        raise ValueError(f"迭代计划多出需求 {extra}")
    return result
