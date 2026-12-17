"""按图片编号与字段顺序比较人工读图，未填、冲突和不确定项不能当真值。"""

import json
import re
from typing import Any

from finintel_poc04.listening import ROOT, ROUNDS
from finintel_poc04.local_audit import TARGETS

KEYS = ["A1", "A2", *[f"B{i}" for i in range(1, 11)]]
WIDTHS = {key: len(fields.split()) for key, fields in zip(KEYS, TARGETS, strict=True)}
type Answer = tuple[tuple[str, ...], tuple[str, ...]]


def parse(content: str) -> tuple[dict[str, Answer], dict[str, str]]:
    answers = {}
    questions = {}
    for line in content.splitlines():
        if not line.startswith("|["):
            continue
        parts = line.split("|")
        if len(parts) != 7 or parts[-1]:
            raise ValueError("图表复核列数不符")
        link, question, values, units, note = [p.strip() for p in parts[1:-1]]
        key = link[1:].split("]")[0]
        if key not in WIDTHS or key in questions:
            raise ValueError("图表编号无效或重复")
        i = int(key[1:])
        path = f"real-01/safe-{i}.png" if key.startswith("A") else f"real-02/inputs/{i:02}.png"
        if link != f"[{key}](../{path})" or not question:
            raise ValueError("图表链接或题目不符")
        questions[key] = question
        if not values or not units or "不确定" in values + units + note:
            continue
        nums = tuple(
            re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", v.strip().replace("−", "-"))
            for v in values.split("、")
        )
        labels = tuple(u.strip() for u in units.split("、"))
        if len(labels) == 1:
            labels *= WIDTHS[key]
        if (
            len(nums) != WIDTHS[key]
            or len(labels) != len(nums)
            or not all(labels)
            or any(not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", n) for n in nums)
        ):
            raise ValueError(f"{key} 读数或单位格式不符")
        answers[key] = (nums, labels)
    if set(questions) != set(KEYS):
        raise ValueError("复核表缺图")
    return answers, questions


def compare(forms: list[str]) -> dict[str, Any]:
    (a, q), (b, r), (c, s) = map(parse, forms)
    if q != r or q != s:
        raise ValueError("各轮字段顺序不一致")
    missing = [k for k in KEYS if k not in a or k not in b]
    conflicts = [k for k in KEYS if k not in missing and a[k] != b[k] and k not in c]
    return dict(
        first=len(a),
        second=len(b),
        missing_or_uncertain=missing,
        conflicts=conflicts,
        resolved_fields=sum(WIDTHS[k] for k in KEYS if k not in missing + conflicts),
    )


if __name__ == "__main__":
    print(
        json.dumps(
            compare([(ROOT / "charts" / f"{name}.md").read_text() for name in ROUNDS]), indent=2
        )
    )
