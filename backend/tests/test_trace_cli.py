"""查询参数异常必须先于数据库访问失败，并保持输出脱敏。"""

import json
import sys
from io import StringIO
from uuid import uuid4

import pytest

from finintel.entrypoints import trace_report


@pytest.mark.parametrize(
    ("query", "limit"), [("", 1), ("敏" * 65, 1), ("敏感词", 0), ("敏感词", 51)]
)
def test_invalid_query(
    query: str, limit: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FININTEL_DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["trace_report", str(uuid4()), "--limit", str(limit)])
    monkeypatch.setattr(sys, "stdin", StringIO(query + "\n"))
    assert trace_report.main() == 2
    out, err = capsys.readouterr()
    assert not out
    assert "敏" not in err
    assert json.loads(err)["error"] == "ValueError"
