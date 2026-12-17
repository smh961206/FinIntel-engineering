import json
import sys
from pathlib import Path

import pytest
from finintel_poc04 import listening as subject
from finintel_poc04.listening import Clip, Label, distance, evaluate, form, normalize, read_labels
from finintel_poc04.models import AsrResult


def clip(key: str, text: str) -> Clip:
    return Clip(
        key,
        f"{key}.wav",
        AsrResult(
            request_id=key, source_sha256="a" * 64, duration_ms=30000, text=text, elapsed_ms=2100
        ),
    )


def test_numeric_policy() -> None:
    assert normalize("跌 −１,２３４.５０％，ETF。") == "跌-1234.50%etf"
    assert normalize("三千") != normalize("3000")
    assert normalize("-2.0") != normalize("20")
    assert normalize("000001") != "1"
    assert distance("甲乙丙", "甲丁丙戊") == 2
    assert distance("甲乙丙", "甲丙") == 1


def test_forms_do_not_leak_answers_or_accept_reordered_links() -> None:
    rows = [clip(str(i), "机器输出") for i in range(12)]
    a, b = [form(rows, n) for n in subject.ROUNDS[:2]]
    assert "机器输出" not in a + b
    assert a.splitlines()[-12:] != b.splitlines()[-12:]
    assert not read_labels(a, rows, "第一轮")
    with pytest.raises(ValueError, match="链接"):
        read_labels(a.replace(".wav", ".mp3"), rows, "第一轮")
    with pytest.raises(ValueError, match="实体"):
        read_labels(a.replace("| | |", "|指数|银行|"), rows, "第一轮")
    with pytest.raises(ValueError, match="参考稿"):
        read_labels(a.replace("| | |", "|。|无|"), rows, "第一轮")


def test_conflicts_require_both_rounds_and_decision() -> None:
    rows = [clip("x", "沪深300涨"), clip("y", "银行")]
    first = {
        "x": Label("沪深300涨", frozenset({"沪深300"})),
        "y": Label("银航", frozenset({"银航"})),
    }
    second = {**first, "x": Label("沪深300跌", frozenset({"沪深300"}))}
    assert evaluate(rows, first, {}, first)["cer"] is None
    unresolved = evaluate(rows, first, second, {})
    assert unresolved["conflicts"] == ["x"]
    assert unresolved["entity_recall"] is None
    scored = evaluate(rows, first, second, {"x": first["x"]})
    assert scored["cer"] == 1 / 8
    assert scored["entity_recall"] == 0.5
    assert scored["adjudicated"] == ["x"]


def test_empty_denominator_and_stock_code_boundaries() -> None:
    rows = [clip("x", "代码1000001")]
    labels = {"x": Label("代码000001", frozenset({"000001"}))}
    assert evaluate(rows, labels, labels, {})["entity_recall"] == 0
    blank = {"x": Label("代码", frozenset())}
    assert evaluate(rows, blank, blank, {})["entity_recall"] is None


def test_cli_preserves_labels_and_checks_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [clip("x", "银行")]
    monkeypatch.setattr(subject, "ROOT", tmp_path)
    monkeypatch.setattr(subject, "load_clips", lambda _: rows)
    monkeypatch.setattr(sys, "argv", ["listening", "init"])
    subject.main()
    assert json.loads(capsys.readouterr().out)["status"] == "pending_review"
    for name in subject.ROUNDS[:2]:
        f = tmp_path / "blind-v1" / f"{name}.md"
        f.write_text(f.read_text().replace("| | |", "|银行|银行|"))
    with pytest.raises(FileExistsError):
        subject.main()
    monkeypatch.setattr(sys, "argv", ["listening", "score"])
    subject.main()
    assert json.loads(capsys.readouterr().out)["cer"] == 0
    rows[0] = clip("x", "改动")
    with pytest.raises(ValueError, match="版本变化"):
        subject.main()
