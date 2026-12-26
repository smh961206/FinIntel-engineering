"""开发入口回归，只读取版本化文档与本地代码。"""

from pathlib import Path
from typing import Any

import pytest
from finintel.collection.live_poll import PERIOD
from task_context import DEV, ROOT, describe, read_plan


def test_duplicate_field_fails_instead_of_overwriting(tmp_path: Path) -> None:
    path = tmp_path / "tasks.yaml"
    path.write_text("tasks:\n  - id: demo\n    priority: P0\n    priority: P1\n")
    with pytest.raises(ValueError, match="重复字段"):
        read_plan(path)


def test_formal_and_offline_dependencies_are_distinct() -> None:
    task: dict[str, Any] = {
        "id": "B",
        "title": "工作台",
        "depends_on": ["A"],
        "status": "in_progress",
    }
    states = {"A": {"status": "in_progress"}, "B": {"status": "in_progress"}}
    assert "离线 A　正式 A" in describe(task, states, detail=False)
    task["offline_depends_on"] = []
    assert "离线 无　正式 A" in describe(task, states, detail=False)
    states["B"]["status"] = "passed"
    with pytest.raises(ValueError, match="状态不一致"):
        describe(task, states)


def test_task_output_omits_history_and_keeps_acceptance_ids() -> None:
    states = read_plan(DEV / "progress.yaml")["tasks"]
    for task in read_plan(DEV / "backlog.yaml")["tasks"]:
        summary = describe(task, states)
        assert all(code in summary for code in task["acceptance"])
        state = states[task["id"]]
        if "history" in state:
            assert state["history"] in summary
        assert f"（{len(state['evidence'])} 项）" in summary


def test_only_link_to_large_evidence_lists() -> None:
    state = {"status": "in_progress", "evidence": ["hidden-evidence-path"]}
    task = {
        "id": "A",
        "title": "任务",
        "depends_on": [],
        "status": "in_progress",
        "acceptance": ["AT-001"],
        "approval": "offline",
        "deliverable": "样本",
    }
    assert "hidden-evidence-path" not in describe(task, {"A": state})


def test_normal_live_period_matches_product_and_task() -> None:
    tasks = read_plan(DEV / "backlog.yaml")["tasks"]
    capture = next(t for t in tasks if t["id"] == "M1-02")
    period = f"{PERIOD} 秒"
    assert period in (ROOT / "START-HERE.md").read_text().split("## 直播监控")[1]
    assert period in next(
        line
        for line in (ROOT / "docs/product/PRD.md").read_text().splitlines()
        if line.startswith("| 直播检测 |")
    )
    assert any(period in check for check in capture["acceptance_checks"]["AT-001"])


def test_product_and_navigation_cover_real_tasks() -> None:
    from task_context import module_rows, select_module

    plan = read_plan(DEV / "backlog.yaml")["tasks"]
    known = {task["id"] for task in plan}
    rows = module_rows()
    assert {key for label, ids in rows if "`/" not in label for key in ids} == known
    assert all(keys and set(keys) <= known for _, keys in rows)
    assert {task["id"] for task in select_module(plan, "/reports")} == {"M4-03"}
    assert "M1-06" in {task["id"] for task in select_module(plan, "费用")}
    with pytest.raises(ValueError, match="不能为空"):
        select_module(plan, " ")


def test_confirmed_plan_is_complete_and_navigable() -> None:
    from confirmed import load_decisions

    decisions = load_decisions(read_plan(DEV / "backlog.yaml")["tasks"])
    assert len(decisions) == 316 + 18
    assert decisions["D17-02"].owner == "M1-10"
    assert decisions["D17-02"].ui == "UI-041"
    assert decisions["D15-01"].source.endswith("operations.md")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("16:22-23", "缺失主责"),
        ("16:22-24 16:23", "主责重复"),
        ("16:22-24 18:01", "多出需求"),
        ("16:24-22", "逆序"),
    ],
)
def test_confirmed_plan_rejects_drift(change: str, message: str) -> None:
    from confirmed import load_decisions

    plan = read_plan(DEV / "backlog.yaml")["tasks"]
    next(task for task in plan if task["id"] == "M0-07")["decisions"] = change
    with pytest.raises(ValueError, match=message):
        load_decisions(plan)


def test_development_entry_points_link_to_open_source_guidance() -> None:
    guide = "docs/development/open-source.md"
    assert (ROOT / guide).is_file()
    for name in ("START-HERE.md", "AGENTS.md"):
        assert f"]({guide})" in (ROOT / name).read_text(encoding="utf-8")
