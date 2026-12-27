"""现场审计脚本的离线回归，不连接 Docker、数据库或模型。"""

import json
import subprocess
import sys
from unittest.mock import Mock

import pytest
import summary_delivery_audit as audit


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError))
    monkeypatch.setattr(audit.gate, "target", lambda: "fixture")
    client = Mock()
    monkeypatch.setattr(audit.gate, "docker", client)
    monkeypatch.setattr(sys, "argv", ["audit", "--counts", "--expected", "3"])
    return client


def plan(cost: int = 10, rows: int = 2) -> str:
    scan = {"Node Type": "Seq Scan", "Plan Rows": rows}
    return json.dumps(
        [{"Plan": {"Node Type": "Aggregate", "Total Cost": cost, "Plans": [scan]}}]
    )


def test_default_plan_only(offline: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["audit"])
    offline.return_value = plan()
    assert audit.main() == 0
    offline.assert_called_once()
    sql = offline.call_args.kwargs["query"]
    assert "EXPLAIN (FORMAT JSON)" in sql and "ANALYZE" not in sql


def test_grouped_read_only(offline: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    offline.side_effect = [plan(), "1|2|2\n5|1|0"]
    assert audit.main() == 0
    assert len(offline.call_args_list) == 2
    first, second = [item.kwargs["query"] for item in offline.call_args_list]
    assert first.replace("EXPLAIN (FORMAT JSON) ", "") == second
    for token in (
        "READ ONLY",
        "ROLE finintel_app",
        "statement_timeout",
        "lock_timeout",
        "GROUP BY",
        "PARTIAL_SUCCESS",
        "usage_reservations",
        "document_versions",
    ):
        assert token in second
    assert "%(" not in second
    out = capsys.readouterr().out
    assert '"报告版本": [2, 2, 0]' in out and '"停顿验证": [1, 0, 1]' in out
    assert "fixture" not in out


@pytest.mark.parametrize("raw", [plan(cost=200000), plan(rows=10001), "private", "[]"])
def test_refuse_bad_plan(
    offline: Mock, raw: str, capsys: pytest.CaptureFixture[str]
) -> None:
    offline.return_value = raw
    assert audit.main() == 3
    offline.assert_called_once()
    assert "private" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "raw", ["", "1|1|1", "1|3|4", "-1|3|1", "1|1|1\n1|2|2", "secret"]
)
def test_unknown_or_invalid_counts(raw: str) -> None:
    with pytest.raises(ValueError):
        audit.aggregate(raw, 3)


def test_timeout_no_stderr(offline: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    offline.side_effect = [plan(), subprocess.TimeoutExpired("secret", 3)]
    assert audit.main() == 3
    assert "secret" not in capsys.readouterr().out
