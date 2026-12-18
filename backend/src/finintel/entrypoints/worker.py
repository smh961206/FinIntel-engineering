"""Durable Procrastinate worker entrypoint with Fake-only task handlers."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path

from finintel.ai.bootstrap import (
    FAKE_BUDGET_LIMITS,
    AIStack,
    build_fake_ai_stack,
)
from finintel.ai.budget import BudgetLimits
from finintel.ai.prompts import PromptSeedImporter
from finintel.ai.providers import FakeProvider, FakeProviderSettings
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
    queue_database_url,
)
from finintel.config.models import Role
from finintel.db.session import Database
from finintel.heartbeat import write_heartbeat
from finintel.live_maintenance import live_maintenance
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.config import RuntimeConfig
from finintel.runtime.worker import RuntimeWorkerApp, build_runtime_worker
from finintel.timeline import TimelineHandler
from finintel.timeline.partial_report import PartialReportHandler
from finintel.timeline.report_index import KIND as INDEX_KIND
from finintel.timeline.report_index import ReportIndexHandler
from finintel.transcription.correction import CorrectionHandler
from finintel.transcription.entity import KIND as ENTITY_KIND
from finintel.transcription.entity import EntityHandler
from finintel.transcription.persistence import ASRHandler


async def build_application_worker(
    *,
    database: Database,
    queue_database_url: str,
    config: RuntimeConfig,
    config_dir: Path,
    budget_limits: BudgetLimits,
) -> tuple[RuntimeWorkerApp, AIStack]:
    """Compose the offline AI handler into the production worker entrypoint."""
    stack = await build_fake_ai_stack(
        database,
        repo_root=config_dir.parent,
        budget_limits=budget_limits,
    )
    unknown = await build_fake_ai_stack(
        database,
        repo_root=config_dir.parent,
        budget_limits=budget_limits,
        fake_provider=FakeProvider(
            FakeProviderSettings(fault="unknown_after_send"),
        ),
    )
    await PromptSeedImporter(database, stack.resources).import_all(publish=True)
    worker = build_runtime_worker(
        database=database,
        queue_database_url=queue_database_url,
        config=config,
        handlers={
            "ai": stack.handler,
            INDEX_KIND: ReportIndexHandler(),
            ENTITY_KIND: EntityHandler(),
            "live.partial_report": PartialReportHandler(stack.runtime),
            "live_correct": CorrectionHandler(stack.runtime),
            "live_asr": ASRHandler(stack.providers, stack.budgets),
            "timeline.delta": TimelineHandler(stack.resources, stack.runtime),
            "ai_unknown": unknown.handler,
        },
    )
    return worker, stack


async def run_worker() -> None:
    context = await RuntimeContext.build(Role.WORKER)
    config = runtime_config_from_environment()
    await require_recovery_marker(
        context.database,
        schema_revision=CURRENT_MIGRATION_REVISION,
        business_tables=EXPECTED_BUSINESS_TABLES,
    )
    budget_limits = (
        FAKE_BUDGET_LIMITS
        if context.settings.runtime.mode == "fake"
        else BudgetLimits(
            daily_limit=context.settings.budget.daily_limit,
            monthly_limit=context.settings.budget.monthly_limit,
            currency=context.settings.budget.currency,
        )
    )
    worker, stack = await build_application_worker(
        database=context.database,
        queue_database_url=queue_database_url(context.settings),
        config=config,
        config_dir=context.settings.deployment.config_dir,
        budget_limits=budget_limits,
    )
    heartbeat_path = context.settings.deployment.heartbeat_file

    async def heartbeat_loop() -> None:
        while True:
            write_heartbeat(
                heartbeat_path,
                role=Role.WORKER.value,
                runtime_mode=context.settings.runtime.mode,
                capture_enabled=context.settings.runtime.capture_enabled,
                paid_calls_enabled=context.settings.runtime.paid_calls_enabled,
                business_runtime="ready",
            )
            await asyncio.sleep(5)

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    try:
        async with (
            worker.app.open_async(),
            live_maintenance(
                worker.runtime, stack.providers, context.settings.deployment.media_dir
            ),
        ):
            await worker.app.run_worker_async(
                queues=list(config.queues.queues),
                concurrency=max(queue.concurrency for queue in config.queues.queues.values()),
                name="worker",
                wait=True,
                listen_notify=True,
                fetch_job_polling_interval=0.2,
                update_heartbeat_interval=config.queues.limits.heartbeat_seconds,
                stalled_worker_timeout=max(
                    3.0,
                    config.queues.limits.heartbeat_seconds * 3,
                ),
                install_signal_handlers=True,
                delete_jobs="never",
            )
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        heartbeat_path.unlink(missing_ok=True)
        await context.close()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
