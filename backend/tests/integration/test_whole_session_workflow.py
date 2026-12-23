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
def test_account_closeout_creates_summary_tasks_without_final_timeline() -> None:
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
            assert tasks
            assert all(task.input_manifest["semantic_inputs"]["code"] == "PT-010" for task in tasks)
            assert all(
                task.input_manifest["semantic_inputs"].get("source_mode")
                == "final-transcript-tasks-v1"
                for task in tasks
            )
            assert all(
                "orchestrate" not in task.input_manifest["semantic_inputs"] for task in tasks
            )
        finally:
            await database.dispose()

    asyncio.run(scenario())
