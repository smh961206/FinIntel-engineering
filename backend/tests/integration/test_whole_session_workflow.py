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
from finintel.timeline.transcript_final import freeze_report, windows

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
            # 此用例专门验证旧版逐页任务继续收尾；v1.3 的三任务走 test_three_summary_tasks。
            current = await stack.prompts.published_snapshot("PT-010")
            legacy = await stack.prompts.save_draft(
                code="PT-010",
                body="专题版 v1.2.9 逐页规划兼容样本",
                variables=current.task.variables,
                output_schema=current.task.output_schema,
                change_reason="验证旧协议续排和来源运行",
            )
            await stack.prompts.publish(legacy.id)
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
            assert all(task.input_manifest["semantic_inputs"]["code"] == "PT-010" for task in tasks)
            assert all(
                task.input_manifest["semantic_inputs"].get("source_mode")
                == "final-transcript-tasks-v1"
                for task in tasks
            )
            assert all(
                "orchestrate" not in task.input_manifest["semantic_inputs"] for task in tasks
            )

            # 逐页推进并确认落库；所有分页完成后必须进入综述规划并带上真实来源运行。
            frozen = await freeze_report(stack, session)
            pages = windows(frozen.coverage)
            assert len(pages) == 2

            async def complete_pending() -> None:
                async with database.session_factory.begin() as db:
                    row = await db.scalar(
                        select(Task).where(Task.kind == "live.summary", Task.state == "QUEUED")
                    )
                    assert row is not None
                    page = int(row.input_manifest["semantic_inputs"]["page"])
                    refs = [str(line.anchor_id) for line in pages[page]]
                    row.state = "SUCCESS"
                    row.result_manifest = {
                        "run_id": f"chapter-run-{page}",
                        "output": {
                            "title": f"分章{page}",
                            "brief": f"第{page}页主线",
                            "brief_anchor_refs": refs[:1],
                            "brief_evidence_refs": [],
                            "sections": [
                                {
                                    "heading": f"主题{page}",
                                    "text": pages[page][0].text,
                                    "kind": "creator_statement",
                                    "anchor_refs": refs,
                                    "evidence_refs": [],
                                }
                            ],
                            "limitations": [],
                        },
                    }

            await complete_pending()
            second = await handler.scan(runtime, live=False, selected=session)
            assert second is not None
            await complete_pending()

            root = await handler.plan(live=False, selected=session)
            assert root is not None
            assert root.node is not None
            assert root.node.root
            assert root.draft.semantic_inputs["page"] == 2
            assert root.draft.semantic_inputs["source_mode"] == "final-transcript-tasks-v1"
            assert root.source_runs == ("chapter-run-0", "chapter-run-1")
            created_root = await handler.scan(runtime, live=False, selected=session)
            assert created_root is not None
            async with database.session() as db:
                task = await db.get(Task, created_root)
                assert task is not None
                assert task.input_manifest["semantic_inputs"]["edition"] == "综述"
        finally:
            await database.dispose()

    asyncio.run(scenario())
