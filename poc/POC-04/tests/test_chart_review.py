import pytest
from finintel_poc04.chart_review import WIDTHS, compare


def sheet(answer: str, unit: str = "元") -> str:
    lines = []
    for k, n in WIDTHS.items():
        path = (
            f"real-01/safe-{k[1:]}.png"
            if k.startswith("A")
            else f"real-02/inputs/{int(k[1:]):02}.png"
        )
        values = answer if k == "B3" else "、".join(["0"] * n)
        lines.append(f"|[{k}](../{path})|题目|{values}|{unit if k == 'B3' else '元'}| |")
    return "\n".join(lines)


def test_disputes_require_two_reads_and_decision() -> None:
    a = sheet("002.10")
    blank = sheet("")
    assert compare([a, blank, a])["missing_or_uncertain"] == ["B3"]
    assert compare([a, sheet("不确定"), a])["resolved_fields"] == 31
    for b in [sheet("2.10"), sheet("002.1"), sheet("002.10", "万元"), sheet("-002.10")]:
        assert compare([a, b, blank])["conflicts"] == ["B3"]
        assert compare([a, b, a])["resolved_fields"] == 32


def test_wrong_link_or_values_fail_closed() -> None:
    a = sheet("100")
    for invalid in [sheet("1、2"), a.replace("03.png", "04.png"), a + a]:
        with pytest.raises(ValueError, match=r"图表|格式"):
            compare([a, a, invalid])
