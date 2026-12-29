"""M1-14 临时 PG17。只替换目标发现和传输，执行积压脚本的原始只读 SQL。

沿用 test_m1_pipeline.sh 的 M004 连接和合成任务。只在临时库构造证据，
不启动 Worker，不投递 Outbox，不连接 Docker、平台、模型或实际媒体。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from test_runtime_integration import connect, draft
from test_worker_catchup_pg import _isolated_database, _runtime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_SYNC_DSN"), reason="需要 M004 隔离 PG17"),
]

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
DB = "pg17-fixture"
ASR = "live_segment.asr"
CANARY = "fixture-must-not-appear-in-query-output"
Connection = psycopg.Connection[dict[str, Any]]


def _check_fixture_dsn() -> None:
    # 拒绝任意连接串、默认端口和 libpq 环境重定向，不回显 DSN 或解析错误。
    match = re.fullmatch(
        r"postgresql://finintel_app@127\.0\.0\.1:([1-9][0-9]{3,4})/(finintel|m004_test|m003_test)",
        os.environ["M004_APP_SYNC_DSN"],
    )
    if not match or any(
        os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
    ):
        pytest.fail("仅允许 M004 本机隔离库，禁止连接目标重定向", pytrace=False)
    port, name = match.groups()
    if not 1024 <= int(port) <= 65535 or int(port) == 5432:
        pytest.fail("需要临时映射端口", pytrace=False)
    if name == "finintel" and (os.getenv("PGHOST"), os.getenv("PGPORT")) != ("127.0.0.1", port):
        pytest.fail("临时库与 test_m1_pipeline.sh 导出的目标不一致", pytrace=False)


def _read_only(reader: Connection, *args: str, query: str) -> str:
    """以同一应用角色执行完整 SQL，遍历多语句结果，不重写查询或拼入测试行。"""
    assert args[:5] == ("exec", "-i", DB, "psql", "-XwAtq")
    assert query.lstrip().startswith("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;")
    assert query.rstrip().endswith("COMMIT;")
    assert "SET LOCAL ROLE finintel_app;" in query
    assert reader.info.transaction_status == TransactionStatus.IDLE
    payloads = []
    # query 只来自仓库脚本，参数由 observe 按规范 UUID 和数据库时间生成。
    with reader.cursor() as cursor:
        cursor.execute(query, prepare=False)
        while True:
            if cursor.description:
                (row,) = cursor.fetchall()
                payloads.append(row["json_build_object"])
            if not cursor.nextset():
                break
    assert reader.info.transaction_status == TransactionStatus.IDLE
    (payload,) = payloads
    raw = json.dumps(payload)
    assert CANARY not in raw
    return raw


@dataclass
class Batch:
    writer: Connection
    script: ModuleType
    prior_orphans: int
    ids: list[UUID] = field(default_factory=list)
    reservations: list[UUID] = field(default_factory=list)

    def add(self, kind: str, state: str, **inputs: object) -> UUID:
        key = uuid4()
        fake = replace(draft(task_id=key), kind=kind, semantic_inputs={**inputs, "private": CANARY})
        self.writer.execute(
            """INSERT INTO finintel.tasks
            (id, kind, state, idempotency_key, input_manifest, dispatch_generation)
            VALUES (%s,%s,%s,%s,%s,1)""",
            (key, fake.kind, state, fake.idempotency_key(), Jsonb(fake.manifest())),
        )
        self.ids.append(key)
        return key

    def observe(self, before: Any = None) -> Any:
        # 原查询先读完整临时库，其他集成测试可能留下未完成任务。仅把本用例的
        # 任务交给判定函数。保留查询得到的每条记录、采样时间和实际目标摘要。
        snap = self.script.observe(before)
        own = {str(key) for key in self.ids}
        selected = [t for t in snap.tasks if t.id in own]
        # 事务边界与总行数必须来自真实查询。费用如果脱离调用归属，不能被过滤掉。
        assert snap.orphan_fees == self.prior_orphans
        return replace(snap, tasks=selected, orphan_fees=snap.orphan_fees - self.prior_orphans)

    def attempt(self, key: UUID, generation: int) -> UUID:
        attempt = uuid4()
        self.writer.execute(
            """INSERT INTO finintel.task_attempts
            (id,task_id,attempt_no,fence,dispatch_generation,state,heartbeat_at,lease_expires_at)
            VALUES (%s,%s,%s,%s,%s,'RUNNING',now(),now()+interval '5 minutes')""",
            (attempt, key, generation, generation, generation),
        )
        return attempt

    def charge(self, attempt: UUID, *, via_tool: bool, state: str) -> UUID:
        run, tool, day, month, reservation = (uuid4() for _ in range(5))
        self.writer.execute(
            """INSERT INTO finintel.agent_runs
            (id, task_attempt_id, agent_kind, model_snapshot, input_manifest, state)
            VALUES (%s,%s,'fixture','{}','{}','UNKNOWN_EXTERNAL')""",
            (run, attempt),
        )
        if via_tool:
            self.writer.execute(
                """INSERT INTO finintel.tool_calls
                (id,agent_run_id,call_no,tool_name,tool_version,arguments,state)
                VALUES (%s,%s,1,'fixture','1','{}','FAILED')""",
                (tool, run),
            )
        self.writer.execute(
            """INSERT INTO finintel.budget_periods
            (id,kind,period_start,period_end,currency,limit_amount)
            VALUES (%s,'day',clock_timestamp(),now()+interval '1 day','CNY',1),
                   (%s,'month',clock_timestamp(),now()+interval '1 month','CNY',1)""",
            (day, month),
        )
        self.writer.execute(
            """INSERT INTO finintel.usage_reservations
            (id,agent_run_id,tool_call_id,request_key,day_budget_id,month_budget_id,
             estimated_amount,state) VALUES (%s,%s,%s,%s,%s,%s,0,%s)""",
            (
                reservation,
                None if via_tool else run,
                tool if via_tool else None,
                f"{CANARY}-{reservation}",
                day,
                month,
                state,
            ),
        )
        self.reservations.append(reservation)
        return reservation

    def finish(self, key: UUID) -> None:
        with self.writer.transaction():
            self.writer.execute(
                """UPDATE finintel.task_attempts SET state='SUCCEEDED', ended_at=now()
                   WHERE task_id=%s AND state='RUNNING'""",
                (key,),
            )
            self.writer.execute(
                "UPDATE finintel.tasks SET state='SUCCESS',updated_at=now() WHERE id=%s", (key,)
            )

    def close(self) -> None:
        # 只收尾自己创建的合成记录，失败时也不遗留有效租约、可领取任务或费用等待。
        with self.writer.transaction():
            self.writer.execute(
                "UPDATE finintel.usage_reservations SET state='released' WHERE id=ANY(%s::uuid[])",
                (self.reservations,),
            )
            self.writer.execute(
                """UPDATE finintel.task_attempts SET state='ABORTED',ended_at=now()
                   WHERE task_id=ANY(%s::uuid[]) AND state='RUNNING'""",
                (self.ids,),
            )
            self.writer.execute(
                """UPDATE finintel.tasks SET state='CANCELLED',updated_at=now()
                   WHERE id=ANY(%s::uuid[])
                     AND state IN ('QUEUED','RUNNING','PENDING','RETRY_WAITING')""",
                (self.ids,),
            )


@pytest.fixture
def batch(monkeypatch: pytest.MonkeyPatch) -> Iterator[Batch]:
    _check_fixture_dsn()
    monkeypatch.syspath_prepend(str(SCRIPTS))
    script = importlib.import_module("worker_backlog")
    assert script.__file__
    assert Path(script.__file__).resolve() == SCRIPTS / "worker_backlog.py"
    with connect() as reader, connect() as writer:
        for conn in (reader, writer):
            assert conn.info.server_version // 10000 == 17
            assert conn.info.user == "finintel_app"
        reader.execute("SET default_transaction_read_only = on")

        def transport(*args: str, query: str) -> str:
            return _read_only(reader, *args, query=query)

        monkeypatch.setattr(
            script, "gate", SimpleNamespace(PROJECT="fixture", target=lambda: DB, docker=transport)
        )
        group = Batch(writer, script, script.observe(None).orphan_fees)
        try:
            yield group
        finally:
            group.close()


def test_real_query_keeps_old_ids_across_redispatch_and_new_successes(batch: Batch) -> None:
    batch.add("live.summary", "SUCCESS", code="PT-010")
    old = batch.add(ASR, "RUNNING", sequence_no=7, audio={"start_ms": 93000, "sample_count": 16000})
    first = batch.attempt(old, 1)
    base = batch.observe()
    (item,) = base.tasks
    assert (item.id, item.sequence_no, item.start_ms, item.lease_error) == (
        str(old),
        7,
        93000,
        False,
    )

    new = batch.add("live.analysis", "SUCCESS", code="PT-003")
    layout = batch.add("transcript.reading_layout", "QUEUED", window=4)
    batch.writer.execute(
        "UPDATE finintel.tasks SET dispatch_generation=2,updated_at=now() WHERE id=%s", (old,)
    )
    mismatch = batch.observe(base)
    by_id = {t.id: t for t in mismatch.tasks}
    assert by_id[str(new)].stage == "live.topics"
    assert by_id[str(layout)].sequence_no == 24
    assert by_id[str(old)].lease_error
    assert "lease_errors" in batch.script.report(mismatch, base)["alerts"]

    with batch.writer.transaction():
        batch.writer.execute(
            "UPDATE finintel.task_attempts SET state='LOST',ended_at=now() WHERE id=%s", (first,)
        )
        batch.attempt(old, 2)
    batch.finish(layout)
    chasing = batch.script.report(batch.observe(base), base)
    assert chasing["exit_code"] == 2
    assert chasing["old"]["unfinished"] == 1
    assert chasing["new"]["success"] == 2
    assert chasing["stages"][ASR]["redispatched_old"] == 1
    batch.finish(old)
    done = batch.script.report(batch.observe(base), base)
    assert done["exit_code"] == 0
    assert done["old"]["success"] == 1
    assert done["new"]["total"] == 2
    assert not done["media_coverage_verified"]


def test_real_query_attributes_unsettled_direct_and_tool_calls_across_attempts(
    batch: Batch,
) -> None:
    key = batch.add(ASR, "RUNNING")
    first = batch.attempt(key, 1)
    submitted = batch.charge(first, via_tool=True, state="submitted")
    base = batch.observe()
    (task,) = base.tasks
    assert task.submitted == 1
    assert not task.reconcile

    with batch.writer.transaction():
        batch.writer.execute(
            "UPDATE finintel.task_attempts SET state='LOST',ended_at=now() WHERE id=%s", (first,)
        )
        batch.writer.execute(
            "UPDATE finintel.tasks SET dispatch_generation=2,updated_at=now() WHERE id=%s", (key,)
        )
        second = batch.attempt(key, 2)
    (moved,) = batch.observe(base).tasks
    assert not moved.lease_error
    assert moved.hold
    assert moved.reconcile
    batch.charge(second, via_tool=False, state="unknown")
    batch.finish(key)
    # 即使任务已成功，再取新快照也必须找出尚未确认费用的任务。
    (pending,) = batch.observe().tasks
    assert (pending.state, pending.submitted, pending.unknown) == ("SUCCESS", 1, 1)
    batch.writer.execute(
        "UPDATE finintel.usage_reservations SET state='released' WHERE id=%s", (submitted,)
    )
    blocked = batch.script.report(batch.observe(base), base)
    assert blocked["exit_code"] == 3
    assert blocked["old"]["reservations"] == {"reserved": 0, "submitted": 0, "unknown": 1}
    assert blocked["old"]["reconciliation_required"] == 1
    batch.writer.execute(
        "UPDATE finintel.usage_reservations SET state='released' WHERE id=ANY(%s::uuid[])",
        (batch.reservations,),
    )
    assert not batch.observe().tasks
    assert batch.script.report(batch.observe(base), base)["exit_code"] == 0


def test_read_only_snapshot_rejects_unseen_completion_from_earlier_transaction(
    batch: Batch,
) -> None:
    # 事务在基线前创建任务，基线后提交。用另一条连接观测时，按 created_at
    # 单独筛选会漏掉这条已完成任务。实际总行数变化必须让核验返回不可判定。
    with batch.writer.transaction():
        batch.add("live.summary", "SUCCESS", code="PT-010")
        baseline = batch.observe()
        assert not baseline.tasks
    later = batch.observe(baseline)
    assert later.total == baseline.total + 1
    assert not later.tasks
    result = batch.script.report(later, baseline)
    assert result["exit_code"] == 3
    assert "cohort_mismatch" in result["alerts"]


def test_retry_time_agrees_with_scheduler_after_restart(batch: Batch) -> None:
    asyncio.run(_scheduled_retry(batch))


async def _scheduled_retry(batch: Batch) -> None:
    async with _isolated_database() as database:
        future = batch.add(ASR, "RETRY_WAITING", sequence_no=1)
        ready = batch.add(ASR, "PENDING", sequence_no=2)
        batch.writer.execute(
            """UPDATE finintel.tasks SET priority=95, available_at=now()+interval '1 hour'
               WHERE id=%s""",
            (future,),
        )
        base = batch.observe()
        assert await _runtime(database)._waiting_task_ids(limit=4) == [ready]
        assert await _runtime(database)._waiting_task_ids(limit=4) == [ready]
        current = batch.observe(base)
        report = batch.script.report(current, base)
        assert report["exit_code"] == 2
        assert report["old"]["unfinished"] == 2
        assert report["old"]["future_waiting"] == report["old"]["due_waiting"] == 1
        assert report["old"]["oldest_due"]["sequence_no"] == 2
        # 仅移动临时库中合成任务的到期时间，发布脚本仍使用 PG 语句时钟。
        batch.writer.execute("UPDATE finintel.tasks SET available_at=now() WHERE id=%s", (future,))
        assert set(await _runtime(database)._waiting_task_ids(limit=4)) == {ready, future}
        after = batch.script.report(batch.observe(base), base)
        assert after["old"]["future_waiting"] == 0
        assert after["stages"][ASR]["old"]["due_waiting"] == 2
        assert after["exit_code"] == 2
