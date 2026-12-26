"""按任务读取开发计划和证据索引。只读本地 YAML，无需启动服务。"""

import argparse
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "docs/development"


class PlanLoader(yaml.SafeLoader):
    """任务台账不允许同层字段被后一个同名字段静默覆盖。"""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError(f"{node.start_mark} 同一层出现重复字段")
        return result


def read_plan(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        data = yaml.load(stream, Loader=PlanLoader)
    if not isinstance(data, dict):
        raise ValueError(f"{path} 的根节点须为映射")
    return data


def describe(task: dict[str, Any], states: dict[str, Any], *, detail: bool = True) -> str:
    key = task["id"]
    current = states[key]
    if current["status"] != task["status"]:
        raise ValueError(f"{key} 的计划与进度状态不一致")

    def pending(deps: list[str]) -> str:
        return "、".join(dep for dep in deps if states[dep]["status"] != "passed") or "无"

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
        lines.append(f"证据　progress.yaml → tasks.{key}.evidence（{len(current['evidence'])} 项）")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", nargs="?", help="任务 ID，缺省列出进行中任务")
    parser.add_argument("--full", action="store_true", help="追加所选任务完整计划")
    args = parser.parse_args()
    plan = read_plan(DEV / "backlog.yaml")["tasks"]
    states = read_plan(DEV / "progress.yaml")["tasks"]
    if args.task is None:
        if args.full:
            parser.error("--full 需要任务 ID")
        for task in plan:
            if task["status"] == "in_progress":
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
