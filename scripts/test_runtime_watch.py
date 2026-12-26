"""连续窗口、真实业务与失效观测互不混用。"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import runtime_watch as w
from test_runtime_baseline import point


def reading(seconds: int) -> dict[str, Any]:
    db = point(seconds)
    db["tables"][w.RESERVATIONS] = [6, seconds, seconds * 9000, 0, 0]
    return {
        "ids": {"api": "one"},
        "cpu": {"api": ["start", seconds, seconds * 300000]},
        "db": db,
        "activity": {},
    }


def test_streak_is_independent_of_task_and_missing_heartbeat() -> None:
    a = reading(60)
    b = reading(120)
    c = reading(180)
    d = reading(240)
    first = w.window(a, b, {})
    assert first["status"] == "ok"
    assert first["sustained"] == []
    assert first["counts"]["api"] is None
    second = w.window(b, c, first["streak"])
    last = w.window(c, d, second["streak"])
    assert last["sustained"] == ["idle_cpu", "reservation_scans"]
    assert last["reservation_rows"] == 540000
    d["db"]["tables"]["finintel.task_attempts"][3] += 1
    assert w.window(c, d, second["streak"])["sustained"] == ["reservation_scans"]
    d["db"]["tables"][w.RESERVATIONS] = c["db"]["tables"][w.RESERVATIONS]
    assert w.window(c, d, second["streak"])["sustained"] == []


@pytest.mark.parametrize("change", ["id", "cpu", "reset", "gap", "missing", "clock"])
def test_window_is_discarded(change: str) -> None:
    a, b = reading(60), reading(120)
    if change == "id":
        b["ids"]["api"] = "two"
    if change == "cpu":
        b["cpu"]["api"][0] = "restarted"
    if change == "reset":
        b["db"]["reset"] = 1
    if change == "gap":
        b["db"]["epoch"] += 200
    if change == "missing":
        del b["db"]["tables"][w.RESERVATIONS]
    if change == "clock":
        b["cpu"]["api"][1] += 11
    with pytest.raises(ValueError, match=r"容器|统计|中断|时钟"):
        w.window(a, b, {})


def test_retention_gaps_and_reload(tmp_path: Path) -> None:
    old = (datetime.now(UTC) - timedelta(days=9)).date()
    expired = tmp_path / f"runtime-{old}.jsonl"
    expired.write_text("old")
    with patch.object(
        w,
        "collect",
        side_effect=[reading(0), reading(60), OSError("private"), reading(120), reading(180)],
    ):
        assert [w.once(tmp_path)["status"] for _ in range(5)] == [
            "warming",
            "ok",
            "gap",
            "warming",
            "ok",
        ]
    data = w.trends(tmp_path)
    assert not expired.exists()
    assert not data["stale"]
    assert data["latest"]["streak"]["idle_cpu"] == 1
    assert sum(row["windows"] for row in data["days_utc"].values()) == 2
    assert "private" not in str(data)
