"""检查替代方向、范围和一般引用的边界。"""

from pathlib import Path

import pytest
from adr_relations import ADR_DIR, check, lookup, references


def test_real_register_and_two_way_query() -> None:
    changes, refs = check(ADR_DIR)
    result = list(lookup("ADR-281", changes, refs))
    assert any("ADR-212 → ADR-281" in item for item in result)
    assert any("ADR-281 → ADR-282" in item for item in result)
    assert "ADR-282" not in result[-1]
    assert "ADR-280" in result[-1]
    for original in ("ADR-312", "ADR-314"):
        edge = f"{original} → ADR-336　局部修订　"
        for key in (original, "ADR-336"):
            assert any(row.startswith(edge) for row in lookup(key, changes, refs))


def test_references_do_not_infer_replacement_or_parse_years() -> None:
    assert references("ADR-123、124～126，2026 年") == {
        "ADR-123",
        "ADR-124",
        "ADR-125",
        "ADR-126",
    }


def put_example(root: Path, row: str) -> None:
    index = []
    for n, state in [(1, "superseded_by_ADR-002"), (2, "accepted")]:
        name = f"ADR-{n:03}"
        (root / f"{name}.md").write_text(f"- 状态：{state}\n")
        index.append(f"| [{name}]({name}.md) | 示例 | {state} |")
    (root / "README.md").write_text("\n".join(index))
    (root / "relations.md").write_text(row)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("", "未登记"),
        ("| [ADR-001](ADR-001.md) | [ADR-002](ADR-002.md) | 局部修订 | 示例 |", "不符"),
        (
            "| [ADR-002](ADR-002.md) | [ADR-001](ADR-001.md) | 明确替代 | 示例 |",
            "方向错误",
        ),
        (
            "| [ADR-001](ADR-001.md) | [ADR-003](ADR-003.md) | 明确替代 | 示例 |",
            "正文缺失",
        ),
    ],
)
def test_invalid_relation(tmp_path: Path, row: str, message: str) -> None:
    put_example(tmp_path, row)
    with pytest.raises(ValueError, match=message):
        check(tmp_path)


def test_index_cannot_drop_an_explicit_supersession(tmp_path: Path) -> None:
    put_example(tmp_path, "")
    index = tmp_path / "README.md"
    index.write_text(index.read_text().replace("superseded_by_ADR-002", "accepted"))
    with pytest.raises(ValueError, match="修订状态不一致"):
        check(tmp_path)
