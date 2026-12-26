"""按任务读取开发计划和证据索引。只读本地 YAML，无需启动服务。"""

import argparse
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "docs/development"


class PlanLoader(yaml.SafeLoader):
    """任务台账不允许同层字段被后一个同名字段静默覆盖。"""

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError(f"{node.start_mark} 同一层出现重复字段")
        return result


def read_plan(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        data = yaml.load(stream, Loader=PlanLoader)
    if not isinstance(data, dict):
        raise TypeError(f"{path} 的根节点须为映射")
    return data


def describe(
    task: dict[str, Any], states: dict[str, Any], *, detail: bool = True
) -> str:
    key = task["id"]
    current = states[key]
    if current["status"] != task["status"]:
        raise ValueError(f"{key} 的计划与进度状态不一致")

    def pending(deps: list[str]) -> str:
        return (
            "、".join(dep for dep in deps if states[dep]["status"] != "passed") or "无"
        )

    formal = task["depends_on"]
    offline = task.get("offline_depends_on", formal)
    lines = [
        f"{key} {task['title']} · {task['status']}",
        f"未通过的直接前置　离线 {pending(offline)}　正式 {pending(formal)}",
    ]
    if detail:
        lines += [
            f"交付　{task['deliverable']}",
            f"验收　{'、'.join(task['acceptance'])}",
            f"授权类别　{task['approval']}（不授予真实调用或部署权限）",
        ]
        for field, label in (
            ("batch", "批次"),
            ("decisions", "确认范围"),
            ("priority", "优先级"),
            ("scope", "范围"),
            ("entry_gate", "启动条件"),
            ("release_coverage", "全量回归"),
            ("remaining", "待验"),
            ("history", "历史"),
        ):
            value = (
                current.get(field)
                if field in {"remaining", "history", "entry_gate"}
                else task.get(field)
            )
            if value:
                lines.append(f"{label}　{value}")
        for path in current.get("requirement_documents", []):
            lines.append(f"关联　{path}")
        lines.append(
            f"证据　progress.yaml → tasks.{key}.evidence（{len(current['evidence'])} 项）"
        )
    return "\n".join(lines)


def module_rows() -> list[tuple[str, list[str]]]:
    """产品场景与自动生成的导航共用任务 ID，无需额外台账。"""
    rows = []
    for file, width in (("product/capabilities.md", 4), ("design/web-current.md", 5)):
        text = (ROOT / "docs" / file).read_text(encoding="utf-8")
        if width == 5:
            text = text.split("## 导航", 1)[1].split("## ", 1)[0]
        for line in text.splitlines():
            fields = [value.strip() for value in line.split("|")[1:-1]]
            if (
                len(fields) != width
                or fields[-1] == "关联任务"
                or fields[-1].startswith("---")
            ):
                continue
            label = fields[0] if width == 4 else " ".join(fields[:3])
            rows.append((label, fields[-1].split("、")))
    return rows


def select_module(plan: list[dict[str, Any]], keyword: str) -> list[dict[str, Any]]:
    key = keyword.strip().casefold()
    if not key:
        raise ValueError("模块名不能为空")
    ids = {
        task_id
        for label, group in module_rows()
        if key in label.casefold()
        for task_id in group
    }
    return [
        task for task in plan if task["id"] in ids or key in task["title"].casefold()
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", nargs="?", help="任务 ID，缺省列出进行中任务")
    parser.add_argument("--full", action="store_true", help="追加所选任务完整计划")
    parser.add_argument("--module", help="按产品模块、页面、路径或任务标题查找")
    parser.add_argument("--pending", action="store_true", help="只列出未通过的任务")
    parser.add_argument(
        "--decision", help="按已确认需求编号反查主责与原任务，如 D17-02"
    )
    args = parser.parse_args()
    if args.decision and (args.task or args.module is not None or args.pending):
        parser.error("按需求编号反查时不能指定任务或其他筛选")
    if args.task and (args.module is not None or args.pending):
        parser.error("按 ID 查询时不能同时指定模块或待验筛选")
    plan = read_plan(DEV / "backlog.yaml")["tasks"]
    states = read_plan(DEV / "progress.yaml")["tasks"]
    if args.decision:
        from confirmed import load_decisions

        code = args.decision.upper()
        item = load_decisions(plan).get(code)
        if not item:
            parser.error(f"未登记需求 {code}")
        print(f"{code} · {item.status}（整合基线）　{item.text}")
        print(f"来源　{item.source}　原任务　{item.related}　验收　{item.ui}")
        print("决策　ADR-312（体验） ADR-313（采集与处理） ADR-314（工程与运行）")
        args.task = item.owner
    if args.task is None:
        if args.full:
            parser.error("--full 需要任务 ID")
        if args.module is not None:
            plan = select_module(plan, args.module) if args.module.strip() else []
            if not plan:
                parser.error("未找到关联任务，请使用具体模块、页面或路径")
        for task in plan:
            if args.pending and task["status"] == "passed":
                continue
            if args.pending or args.module or task["status"] == "in_progress":
                print(describe(task, states, detail=False))
        return
    task = next((t for t in plan if t["id"] == args.task), None)
    if task is None:
        parser.error(f"未登记任务 {args.task}")
    print(describe(task, states))
    if args.full:
        print(yaml.safe_dump(task, allow_unicode=True, sort_keys=False, width=100))


if __name__ == "__main__":
    main()
