"""实时转写交接专项。合成记录不查询真实服务。"""

from dataclasses import replace

import pytest
import review_realtime_handoff as review
import worker_backlog as b
import worker_rollout as w
from test_worker_backlog import snap, task


def sample() -> tuple[w.Json, w.Json, list[str]]:
    ev = {
        "service": "worker",
        "plan": review.PLAN,
        "baseline": review.BASELINE,
        "worker": "current",
        "old_worker": "old",
    }
    now = snap(
        task(1, "FAILED", 1, stage="other"),
        task(2, "FAILED", 1, stage="other"),
        task(3, "FAILED", 1, stage="other"),
        minute=2,
    )
    return (
        ev,
        b.report(now, snap()),
        ["0|0|0|0", *review.CASES, "1|1|1|1", "1|2|2|1", "1|2|2|1"],
    )


def test_independent_review_preserves_original_failure() -> None:
    ev, report, rows = sample()
    review.validate(ev, report, rows)
    assert report["status"] == "abnormal"
    assert report["exit_code"] == 3
    assert report["new"]["failed"] == 3
    assert report["new"]["success"] == 0
    for key in ev:
        with pytest.raises(w.Refused):
            review.validate({**ev, key: review.OTHER}, report, rows)
    for bad in (
        rows[1:],
        rows[:-1],
        [*rows, rows[1]],
        ["0|0|1|0", *rows[1:]],
        [*rows[:-1], "1|2|1|1"],
        [*rows[:-1], "2|2|2|1"],
        [rows[0], rows[1][:-1] + "f", *rows[2:]],
    ):
        with pytest.raises(w.Refused):
            review.validate(ev, report, bad)


@pytest.mark.parametrize(
    "status",
    ["FAILED", "QUEUED", "RUNNING", "CANCELLED", "PARTIAL_SUCCESS", "WAITING_AUTH"],
)
def test_extra_work_blocks(status: str) -> None:
    ev, _, rows = sample()
    first = task(1, "FAILED", 1, stage="other")
    current = snap(
        first,
        task(2, "FAILED", 1, stage="other"),
        task(3, "FAILED", 1, stage="other"),
        task(4, status, 1),
        minute=2,
    )
    with pytest.raises(w.Refused):
        review.validate(ev, b.report(current, snap()), rows)
    for blocked in (
        replace(first, unknown=1),
        replace(first, hold=True),
        replace(first, lease_error=True),
    ):
        with pytest.raises(w.Refused):
            review.validate(
                ev,
                b.report(
                    snap(blocked, current.tasks[1], current.tasks[2], minute=2), snap()
                ),
                rows,
            )


def test_multiline_tasks() -> None:
    obj, rows = review.decode('{"tasks":[{"n":1},\n {"n":2}]}\nreview_rows\n0|0|0|0\n')
    assert obj["tasks"] == [{"n": 1}, {"n": 2}]
    assert rows == ["0|0|0|0"]
    with pytest.raises(ValueError):
        review.decode('{"tasks":[]}\n0|0|0|0')
