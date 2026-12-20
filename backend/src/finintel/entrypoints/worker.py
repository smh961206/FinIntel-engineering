"""持久任务 Worker。真实 ASR 仅在显式授权范围内注册。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from finintel.ai.bootstrap import (
    FAKE_BUDGET_LIMITS,
    AIStack,
    build_fake_ai_stack,
)
from finintel.ai.budget import BudgetLimits
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import ProviderCapability
from finintel.ai.prompts import PromptSeedImporter
from finintel.ai.providers import FakeProvider, FakeProviderSettings, ProviderRegistration
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
    queue_database_url,
)
from finintel.config.models import ASRNextLive, Role
from finintel.db.models import ProviderConfig
from finintel.db.session import Database
from finintel.heartbeat import write_heartbeat
from finintel.live_maintenance import live_maintenance
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.config import RuntimeConfig
from finintel.runtime.worker import RuntimeWorkerApp, build_runtime_worker
from finintel.secret_store.files import read_private_text
from finintel.timeline import TimelineHandler
from finintel.timeline.partial_report import PartialReportHandler
from finintel.timeline.report_index import KIND as INDEX_KIND
from finintel.timeline.report_index import ReportIndexHandler
from finintel.transcription.correction import CorrectionHandler
from finintel.transcription.entity import KIND as ENTITY_KIND
from finintel.transcription.entity import EntityHandler
from finintel.transcription.persistence import ASRHandler
from finintel.transcription.pilot import resolve_correction_live
from finintel.transcription.real_correction import HANDLER as REAL_CORRECTION_HANDLER
from finintel.transcription.real_correction import MODEL_ROLE as CORRECTION_ROLE
from finintel.transcription.real_correction import RealCorrectionHandler


async def build_application_worker(
    *,
    database: Database,
    queue_database_url: str,
    config: RuntimeConfig,
    config_dir: Path,
    budget_limits: BudgetLimits,
    real_asr: DeepSeekASRProvider | None = None,
    real_sessions: tuple[UUID, ...] = (),
    next_live: ASRNextLive | None = None,
    real_correction: DeepSeekCorrectionProvider | None = None,
) -> tuple[RuntimeWorkerApp, AIStack]:
    """Compose the offline AI handler into the production worker entrypoint."""
    stack = await build_fake_ai_stack(
        database,
        repo_root=config_dir.parent,
        budget_limits=budget_limits,
    )
    if bool(real_asr) != bool(real_sessions or next_live) or (real_sessions and next_live):
        raise ValueError("真实识别适配器与授权场次必须同时配置")
    if real_correction is not None:
        authorized = real_sessions
        if next_live is not None:
            async with database.session() as db:
                selected = await resolve_correction_live(db, next_live)
            authorized = (selected,) if selected is not None else ()
        if real_correction.pilot.session_id not in authorized:
            raise ValueError("真实校对必须使用已经明确授权的识别场次")
        chat_snapshot = {"config_version": "correction-chat-v1", **real_correction.pricing}
        async with database.session_factory.begin() as db:
            await db.execute(
                insert(ProviderConfig)
                .values(
                    provider="deepseek",
                    capability="chat",
                    model_id=real_correction.model_id,
                    config=chat_snapshot,
                    active=True,
                )
                .on_conflict_do_nothing()
            )
            chat_row = await db.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.provider == "deepseek",
                    ProviderConfig.capability == "chat",
                    ProviderConfig.model_id == real_correction.model_id,
                )
            )
            if chat_row is None or not chat_row.active or chat_row.config != chat_snapshot:
                raise ValueError("校对配置与登记价格快照不一致")
            chat_id = str(chat_row.id)
        stack.providers.register(
            ProviderRegistration(
                capability=ProviderCapability.CHAT,
                provider_name="deepseek",
                model_id=real_correction.model_id,
                config_version="correction-chat-v1",
                provider=real_correction,
                provider_config_id=chat_id,
                max_concurrency=1,
            )
        )
        stack.providers.route_role(
            CORRECTION_ROLE, provider_name="deepseek", model_id=real_correction.model_id
        )
    if real_asr is not None:
        model_id = "deepseek-tools-asr"
        config_version = "poc04-asr-v1"
        snapshot = {
            "config_version": config_version,
            "price_version": real_asr.price_version,
            "rate_per_hour": str(real_asr.rate_per_hour),
            "billing_unit": "ceil_second",
        }
        async with database.session_factory.begin() as db:
            await db.execute(
                insert(ProviderConfig)
                .values(
                    provider="deepseek",
                    capability="asr",
                    model_id=model_id,
                    config=snapshot,
                    active=True,
                )
                .on_conflict_do_nothing()
            )
            row = await db.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.provider == "deepseek",
                    ProviderConfig.capability == "asr",
                    ProviderConfig.model_id == model_id,
                )
            )
            if row is None or not row.active or row.config != snapshot:
                raise ValueError("真实 ASR 配置与已登记价格快照不一致")
            registration_id = str(row.id)
        stack.providers.register(
            ProviderRegistration(
                capability=ProviderCapability.ASR,
                provider_name="deepseek",
                model_id=model_id,
                config_version=config_version,
                provider=real_asr,
                provider_config_id=registration_id,
                max_concurrency=config.queues.queues["realtime_asr"].concurrency,
            ),
            default=True,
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
            **(
                {
                    REAL_CORRECTION_HANDLER: RealCorrectionHandler(
                        stack.runtime,
                        real_correction.pilot,
                        config_dir / "ai/correction-glossary.yaml",
                        next_live=next_live,
                    )
                }
                if real_correction is not None
                else {}
            ),
            "live_asr": ASRHandler(
                stack.providers, stack.budgets, real_sessions=real_sessions, next_live=next_live
            ),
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
    deployment = context.settings.deployment
    real_asr = None
    real_correction = None
    if context.settings.runtime.mode == "live_asr":
        assert deployment.asr_api_key_file
        assert deployment.asr_rate_per_hour
        assert deployment.asr_price_version
        real_asr = DeepSeekASRProvider(
            deployment.media_dir,
            SecretStr(read_private_text(deployment.asr_api_key_file)),
            rate_per_hour=deployment.asr_rate_per_hour,
            price_version=deployment.asr_price_version,
            preprocessing=deployment.asr_preprocessing,
        )
        if deployment.correction_pilot is not None:
            real_correction = DeepSeekCorrectionProvider(
                SecretStr(read_private_text(deployment.asr_api_key_file)),
                deployment.correction_pilot,
            )
    real_sessions = deployment.asr_sessions if real_asr else ()
    worker, stack = await build_application_worker(
        database=context.database,
        queue_database_url=queue_database_url(context.settings),
        config=config,
        config_dir=context.settings.deployment.config_dir,
        budget_limits=budget_limits,
        real_asr=real_asr,
        real_sessions=real_sessions,
        next_live=deployment.asr_next_live,
        real_correction=real_correction,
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
                worker.runtime,
                stack.providers,
                context.settings.deployment.media_dir,
                real_asr_sessions=real_sessions,
                next_live=deployment.asr_next_live,
                correction_pilot=deployment.correction_pilot,
                correction_seed_path=deployment.config_dir / "ai/correction-glossary.yaml",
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
        if real_asr is not None:
            await real_asr.close()
        if real_correction is not None:
            await real_correction.close()
        await context.close()


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
