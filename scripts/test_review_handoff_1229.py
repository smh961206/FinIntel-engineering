"""仅用合成的交接报告和账本行，不接触容器或交接目录。"""

import pytest
import review_handoff_1229 as review
import worker_rollout as roll


def test_exact_review_only() -> None:
    ev = {
        "service": review.SERVICE,
        "plan": review.PLAN,
        "baseline": review.BASELINE,
        "worker": "new",
        "old_worker": "old",
    }
    group = {
        "states": {"FAILED": 1},
        "total": 1,
        "blocked": 1,
        "failed": 1,
        "reconciliation_required": 1,
        "missing": 0,
        "lease_errors": 0,
        "unfinished": 0,
        "reservations": {"reserved": 0, "submitted": 0, "unknown": 0},
    }
    report = {
        "status": "abnormal",
        "exit_code": 3,
        "scope": "created_tasks_only",
        "version": 1,
        "alerts": ["blocked", "failed", "reconciliation_required"],
        "stages": {"other": {"redispatched_old": 0}},
        "unattributed_reservations": 0,
        "baseline_unattributed_reservations": 0,
        "old": group,
        "new": group,
    }
    rows = ["0|0|0|0", *(line + "|t" for line in review.CASES)]
    review.check_pair(ev, report, rows)
    assert report["status"] == "abnormal"
    with pytest.raises(roll.Refused):
        review.check_pair(ev, {**report, "status": "complete"}, rows)
    for key in ("worker", "old_worker", "service", "plan", "baseline"):
        with pytest.raises(roll.Refused):
            review.check_pair({**ev, key: review.OTHER}, report, rows)
    for bad in (
        rows[:-1],
        [*rows, rows[-1]],
        ["0|0|1|0", *rows[1:]],
        [*rows[:-1], rows[-1][:-1] + "f"],
        [*rows[:-1], rows[-1].replace("528", "529")],
    ):
        with pytest.raises(roll.Refused):
            review.check_pair(ev, report, bad)
    for side in ("old", "new"):
        for field in ("lease_errors", "unfinished", "missing", "total", "failed"):
            with pytest.raises(roll.Refused):
                review.check_pair(ev, {**report, side: {**group, field: 2}}, rows)
