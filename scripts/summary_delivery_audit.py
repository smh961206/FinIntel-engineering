"""M1-07 从本机 finintel-demo 只读汇总历史部分完成任务。默认只查计划。

PYTHONPATH=backend/src backend/.venv/bin/python -B scripts/summary_delivery_audit.py
追加 --counts --expected 50 执行已检查的计数。退出 0 只表示已取得汇总。
不输出单项、正文、请求、标识或查询计划原文，不代替页面与模型质量验收。
"""

from __future__ import annotations

import argparse
import json
import subprocess
from typing import Any

import check_live_recovery as gate
from finintel.db.models import Task
from finintel.runtime.task_delivery import delivery_state
from psycopg.sql import Literal
from sqlalchemy import case, func, select
from sqlalchemy.dialects import postgresql

GROUPS = ("其他", "报告版本", "分章", "转写", "评测", "停顿验证")
BEGIN = """
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL search_path = pg_catalog;
SET LOCAL statement_timeout = '3s';
SET LOCAL lock_timeout = '250ms';
SET LOCAL max_parallel_workers_per_gather = 0;
SET LOCAL work_mem = '4MB';
SET LOCAL jit = off;
"""


def statement() -> str:
    # 使用实际交付表达式。只处理代码内固定常量，JSON 路径按 PG text[] 传递。
    spec = Task.input_manifest["semantic_inputs"]
    group = case(
        (
            (Task.kind == "live.summary")
            & (spec["summary_stage"].astext == "chapters"),
            2,
        ),
        (
            (Task.kind == "live.summary")
            & Task.result_manifest["result_version_ids"][0].is_not(None),
            1,
        ),
        (Task.kind == "live_segment.asr", 3),
        (Task.kind.like("prompt.test.%"), 4),
        (Task.kind == "transcript.pause_check", 5),
        else_=0,
    )
    query = (
        select(group, func.count(), func.count().filter(delivery_state() == "SUCCESS"))
        .where(Task.state == "PARTIAL_SUCCESS")
        .group_by(group)
    )
    compiled = query.compile(
        dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True}
    )
    values = {}
    for key, value in compiled.params.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        elif isinstance(value, tuple):
            value = list(value)
        values[key] = Literal(value).as_string()
    return str(compiled) % values


def read(db: str, query: str) -> str:
    return gate.docker(
        "exec",
        "-i",
        db,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "-d",
        "finintel",
        query=BEGIN + query + ";\nCOMMIT;",
    )


def inspect_plan(plan: dict[str, Any]) -> dict[str, int]:
    nodes = [plan]
    largest = 0
    while nodes:
        node = nodes.pop()
        nodes.extend(node.get("Plans", []))
        if node["Node Type"] == "Seq Scan":
            largest = max(largest, node["Plan Rows"])
    return {"估算成本": int(plan["Total Cost"]), "最大顺扫预计返回行": largest}


def aggregate(raw: str, expected: int) -> dict[str, list[int]]:
    result: dict[str, list[int]] = {}
    for row in raw.splitlines():
        index, total, success = map(int, row.split("|"))
        if not 0 <= index < len(GROUPS) or not (0 <= success <= total <= expected):
            raise ValueError
        if GROUPS[index] in result or total == 0:
            raise ValueError
        result[GROUPS[index]] = [total, success, total - success]
    if sum(item[0] for item in result.values()) != expected:
        raise ValueError
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--counts", action="store_true")
    parser.add_argument(
        "--expected", type=int, choices=range(1, 101), default=50, metavar="N"
    )
    args = parser.parse_args()
    try:
        db = gate.target()
        sql = statement()
        plan = json.loads(read(db, "EXPLAIN (FORMAT JSON) " + sql))[0]["Plan"]
        stats = inspect_plan(plan)
        print(json.dumps(stats, ensure_ascii=False))
        if args.counts:
            if stats["估算成本"] > 100000 or stats["最大顺扫预计返回行"] > 10000:
                raise ValueError
            result = aggregate(read(db, sql), args.expected)
            print("各组依次为存量、投影成功、未投影成功")
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        subprocess.SubprocessError,
    ):
        print("未取得可信汇总，检查本机目标、计划、超时及样本总数。")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
