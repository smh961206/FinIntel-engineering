import asyncio
import os
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, build_fake_ai_stack
from finintel.ai.prompts import PromptSeedImporter
from finintel.config.models import AnalysisPilot
from finintel.db.models import LiveSession, PlatformAccount, Setting, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_policy import CREATOR_PREFIX, enable_standard_processing
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.timeline.analysis import AnalysisHandler

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17")
def test_account_closeout_creates_one_persistent_workflow_and_checkpoints() -> None:
    from test_coverage_db import seed_ended

    async def scenario() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with database.session_factory.begin() as db:
                await enable_standard_processing(db)
            segments = tuple(
                (index * 1000, (index + 1) * 1000, f"最终稿{index}") for index in range(35)
            )
            session = await seed_ended(database, segments)
            async with database.session_factory.begin() as db:
                live = await db.get(LiveSession, session)
                assert live is not None
                account = await db.get(PlatformAccount, live.account_id)
                assert account is not None
                db.add(
                    Setting(
                        key=CREATOR_PREFIX + str(account.creator_id),
                        value={
                            "settings": {"summary": True, "timeline": True},
                            "since": {
                                "summary": live.created_at.isoformat(),
                                "timeline": live.created_at.isoformat(),
                            },
                        },
                    )
                )
            stack = await build_fake_ai_stack(
                database, repo_root=ROOT, budget_limits=FAKE_BUDGET_LIMITS
            )
            await PromptSeedImporter(database, stack.resources).import_all(publish=True)
            config = load_runtime_config(ROOT)
            runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
            handler = AnalysisHandler(
                stack,
                AnalysisPilot(session_id="account", limit_cny=Decimal("5"), max_calls=100),
            )
            async with database.session() as db:
                assert await handler.allowed(db, session, False) is not None

            created = await handler.scan(runtime, live=False, selected=session)

            assert created is not None
            async with database.session() as db:
                tasks = list(
                    (await db.scalars(select(Task).where(Task.kind == "live.summary"))).all()
                )
            assert len(tasks) == 1
            task = tasks[0]
            inputs = task.input_manifest["semantic_inputs"]
            assert inputs["orchestrate"] == "whole-session-parallel-v1"
            assert inputs["source_mode"] == "whole-session-parallel-v1"

            claim = await runtime.claim(
                task_id=task.id,
                dispatch_generation=task.dispatch_generation,
                worker_id="whole-session-test",
            )
            assert not isinstance(claim, str)
            await runtime.begin_workflow_step(claim, "whole-session-parallel-v1", "timeline.page.0")
            await runtime.save_workflow_checkpoint(
                claim,
                "whole-session-parallel-v1",
                "timeline.page.0",
                {"digest": inputs["digest"], "output": {"entries": []}, "run_id": "run-0"},
                progress=Decimal("0.1"),
            )
            current = await runtime.get_task(task.id)
            state = current.task.result_manifest["workflows"]["whole-session-parallel-v1"]
            assert state["steps"]["timeline.page.0"]["run_id"] == "run-0"
            assert state["inflight"] == []
            assert current.task.result_manifest["side_effect_state"] == "confirmed"
        finally:
            await database.dispose()

    asyncio.run(scenario())
