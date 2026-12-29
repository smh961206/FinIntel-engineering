"""持久任务 Worker。真实 ASR 仅在显式授权范围内注册。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from uuid import UUID

from procrastinate.worker import Worker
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
from finintel.ai.prompt_review import PromptReviewHandler
from finintel.ai.prompts import PromptSeedImporter
from finintel.ai.providers import FakeProvider, FakeProviderSettings, ProviderRegistration
from finintel.ai.service_runtime import (
    RuntimeServiceKey,
    SharedCredentialVersion,
    StoredRuntimeVersion,
    mark_loaded,
    mark_shared_loaded,
    open_shared_credential,
    prepare_runtime,
)
from finintel.ai.worker_versions import SHARED, claim_switch, published, report
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
    queue_database_url,
)
from finintel.auth.platform_sessions import installation_id
from finintel.config.models import (
    AnalysisPilot,
    ASRNextLive,
    CorrectionPilot,
    DeploymentSettings,
    ReadingLayoutPilot,
    Role,
)
from finintel.db.models import ProviderConfig
from finintel.db.session import Database
from finintel.entrypoints.worker_control import WorkerControl
from finintel.heartbeat import write_heartbeat
from finintel.live_maintenance import live_maintenance
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.config import RuntimeConfig
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.worker import (
    RuntimeWorkerApp,
    build_runtime_worker,
    fetch_poll_interval,
)
from finintel.secret_store.crypto import CredentialCipher
from finintel.timeline import TimelineHandler
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.manual import ManualReport
from finintel.timeline.partial_report import PartialReportHandler
from finintel.timeline.report_index import KIND as INDEX_KIND
from finintel.timeline.report_index import ReportIndexHandler
from finintel.transcription.correction import CorrectionHandler
from finintel.transcription.entity import KIND as ENTITY_KIND
from finintel.transcription.entity import EntityHandler
from finintel.transcription.persistence import ASRHandler
from finintel.transcription.pilot import resolve_correction_live
from finintel.transcription.reading_layout_jobs import KIND as READING_LAYOUT_KIND
from finintel.transcription.reading_layout_jobs import MODEL_ROLE as READING_LAYOUT_ROLE
from finintel.transcription.reading_layout_jobs import ReadingLayoutHandler
from finintel.transcription.real_correction import HANDLER as REAL_CORRECTION_HANDLER
from finintel.transcription.real_correction import MODEL_ROLE as CORRECTION_ROLE
from finintel.transcription.real_correction import RealCorrectionHandler


class _QueueWorker(Worker):
    async def run(self) -> None:
        await super().run()  # type: ignore[no-untyped-call]
        # 3.12.0 的最后一次 fetch 超时会跳过注销且正常返回。此时不可证明
        # 已经排空。只读核对该版本的异常标志，不干预队列内部任务或停止事件。
        if self._database_unresponsive:
            raise RuntimeError("队列抓取未确认，不能证明 Worker 已排空")


def _pro_loaded_marker_state(
    real_pro: DeepSeekCorrectionProvider | None, requested_queues: list[str]
) -> bool | None:
    """返回本次 Worker 应写入的 Pro 加载标记；None 表示无权修改共享状态。"""

    if real_pro is not None:
        return True
    # 未限制队列的全量 Worker 或主实时路由负责清除旧标记；仅批处理或其它
    # 专用队列的 Worker 不应改变由主 Worker 维护的 Pro 状态。
    if not requested_queues or "realtime_analysis" in requested_queues:
        return False
    return None


async def build_application_worker(
    *,
    database: Database,
    queue_database_url: str,
    config: RuntimeConfig,
    config_dir: Path,
    budget_limits: BudgetLimits,
    real_asr: DeepSeekASRProvider | None = None,
    analysis_pilot: AnalysisPilot | None = None,
    real_sessions: tuple[UUID, ...] = (),
    next_live: ASRNextLive | None = None,
    account_mode: bool = False,
    real_correction: DeepSeekCorrectionProvider | None = None,
    real_reading: DeepSeekCorrectionProvider | None = None,
    real_pro: DeepSeekCorrectionProvider | None = None,
    runtime_configs: dict[RuntimeServiceKey, StoredRuntimeVersion] | None = None,
    shared_credential: SharedCredentialVersion | None = None,
    pro_loaded_state: bool | None = None,
) -> tuple[RuntimeWorkerApp, AIStack]:
    """Compose the offline AI handler into the production worker entrypoint."""
    stack = await build_fake_ai_stack(
        database,
        repo_root=config_dir.parent,
        budget_limits=budget_limits,
    )
    stack.budgets.account_mode = account_mode
    if account_mode and (real_sessions or next_live or not real_correction or not real_reading):
        raise ValueError("长期处理必须单独配置三个阶段")
    if bool(real_asr) != bool(real_sessions or next_live or account_mode) or (
        real_sessions and next_live
    ):
        raise ValueError("真实识别适配器与授权场次必须同时配置")
    correction_pilot = real_correction.pilot if real_correction else None
    reading_pilot = real_reading.pilot if real_reading else None
    if correction_pilot is not None and not isinstance(correction_pilot, CorrectionPilot):
        raise ValueError("校对授权类型错误")
    if reading_pilot is not None and not isinstance(reading_pilot, ReadingLayoutPilot):
        raise ValueError("语义分段授权类型错误")
    chat_provider = real_correction or real_reading
    if analysis_pilot and (
        not chat_provider
        or not real_asr
        or account_mode != (analysis_pilot.session_id == "account")
        or (not account_mode and real_sessions != (analysis_pilot.session_id,))
    ):
        raise ValueError("分析范围必须匹配文字处理授权")
    managed_flash = runtime_configs.get("deepseek.flash") if runtime_configs else None
    managed_asr = runtime_configs.get("deepseek.asr") if runtime_configs else None
    if runtime_configs and shared_credential is None:
        raise ValueError("缺少 DeepSeek 统一凭据")
    credential_revision = shared_credential.revision if shared_credential else None
    if chat_provider is not None:
        authorized = real_sessions
        if next_live is not None:
            async with database.session() as db:
                selected = await resolve_correction_live(db, next_live)
            authorized = (selected,) if selected is not None else ()
        for pilot in (correction_pilot, reading_pilot):
            if account_mode:
                if pilot is None or pilot.session_id != "account":
                    raise ValueError("长期处理场景配置不匹配")
                continue
            if pilot is not None and pilot.session_id == "next_live" and next_live is not None:
                continue
            if pilot is not None and pilot.session_id not in authorized:
                raise ValueError("真实文字处理必须属于已经明确授权的识别场次")
        if real_correction and real_reading and real_correction.pricing != real_reading.pricing:
            raise ValueError("同一 Flash 路由须使用一致的已审核价格快照")
        for provider, managed_chat, suffix in (
            (chat_provider, managed_flash, ""),
            (real_pro, runtime_configs.get("deepseek.pro") if runtime_configs else None, ".pro"),
        ):
            if provider is None:
                continue
            if suffix and (not managed_chat or provider.model_id != managed_chat.values.model_id):
                raise ValueError("Pro 缺少独立运行配置")
            chat_version = managed_chat.adapter_version if managed_chat else "correction-chat-v1"
            chat_snapshot = {"config_version": chat_version, **provider.pricing}
            if managed_chat and managed_chat.revision > 1:
                chat_snapshot.update(
                    {
                        "runtime_revision": str(managed_chat.revision),
                        "endpoint": managed_chat.values.endpoint,
                    }
                )
            async with database.session_factory.begin() as db:
                await db.execute(
                    insert(ProviderConfig)
                    .values(
                        provider="deepseek",
                        capability="chat",
                        model_id=provider.model_id,
                        config=chat_snapshot,
                        active=True,
                    )
                    .on_conflict_do_nothing()
                )
                chat_row = await db.scalar(
                    select(ProviderConfig).where(
                        ProviderConfig.provider == "deepseek",
                        ProviderConfig.capability == "chat",
                        ProviderConfig.model_id == provider.model_id,
                    )
                )
                if chat_row is None or not chat_row.active:
                    raise ValueError("文字处理适配器登记未启用")
                if managed_chat:
                    chat_row.config = chat_snapshot
                    await mark_loaded(db, managed_chat)
                elif chat_row.config != chat_snapshot:
                    raise ValueError("文字处理配置与登记价格快照不一致")
                chat_id = str(chat_row.id)
            stack.providers.register(
                ProviderRegistration(
                    capability=ProviderCapability.CHAT,
                    provider_name="deepseek",
                    model_id=provider.model_id,
                    config_version=chat_version,
                    runtime_revision=managed_chat.revision if managed_chat else None,
                    credential_revision=credential_revision,
                    provider=provider,
                    provider_config_id=chat_id,
                    max_concurrency=config.queues.queues["realtime_analysis"].concurrency,
                )
            )
            if analysis_pilot:
                stack.providers.route_role(
                    "live_analysis" + suffix, provider_name="deepseek", model_id=provider.model_id
                )
            if correction_pilot:
                stack.providers.route_role(
                    CORRECTION_ROLE + suffix, provider_name="deepseek", model_id=provider.model_id
                )
            if reading_pilot:
                stack.providers.route_role(
                    READING_LAYOUT_ROLE + suffix,
                    provider_name="deepseek",
                    model_id=provider.model_id,
                )
    if real_asr is not None:
        model_id = real_asr.model_id
        config_version = managed_asr.adapter_version if managed_asr else "poc04-asr-v1"
        snapshot = {
            "config_version": config_version,
            "price_version": real_asr.price_version,
            "rate_per_hour": str(real_asr.rate_per_hour),
            "billing_unit": "ceil_second",
        }
        if managed_asr and managed_asr.revision > 1:
            snapshot.update(
                {
                    "runtime_revision": str(managed_asr.revision),
                    "endpoint": managed_asr.values.endpoint,
                    "preprocessing": real_asr.preprocessing,
                }
            )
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
            if row is None or not row.active:
                raise ValueError("ASR 适配器登记未启用")
            if managed_asr:
                row.config = snapshot
                await mark_loaded(db, managed_asr)
            elif row.config != snapshot:
                raise ValueError("真实 ASR 配置与已登记价格快照不一致")
            registration_id = str(row.id)
        stack.providers.register(
            ProviderRegistration(
                capability=ProviderCapability.ASR,
                provider_name="deepseek",
                model_id=model_id,
                config_version=config_version,
                runtime_revision=managed_asr.revision if managed_asr else None,
                credential_revision=credential_revision,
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
            "prompt.review": PromptReviewHandler(
                stack.runtime,
                config_dir / "ai/correction-glossary.yaml",
                analysis_pilot,
                correction_pilot=correction_pilot,
                reading_pilot=reading_pilot,
            ),
            INDEX_KIND: ReportIndexHandler(),
            ENTITY_KIND: EntityHandler(),
            **({"live.analysis": ManualReport(stack, analysis_pilot)} if analysis_pilot else {}),
            "live.partial_report": PartialReportHandler(stack.runtime),
            "live_correct": CorrectionHandler(stack.runtime),
            READING_LAYOUT_KIND: ReadingLayoutHandler(
                stack.runtime, reading_pilot, next_live=next_live
            ),
            **(
                {
                    REAL_CORRECTION_HANDLER: RealCorrectionHandler(
                        stack.runtime,
                        correction_pilot,
                        config_dir / "ai/correction-glossary.yaml",
                        next_live=next_live,
                    )
                }
                if correction_pilot is not None
                else {}
            ),
            "live_asr": ASRHandler(
                stack.providers, stack.budgets, real_sessions=real_sessions, next_live=next_live
            ),
            "timeline.delta": TimelineHandler(stack.resources, stack.runtime),
            "ai_unknown": unknown.handler,
        },
    )
    if shared_credential is not None:
        async with database.session_factory.begin() as db:
            await mark_shared_loaded(db, shared_credential, pro_loaded=pro_loaded_state)
    return worker, stack


async def load_managed_providers(
    database: Database,
    cipher: CredentialCipher,
    deployment: DeploymentSettings,
) -> tuple[
    DeepSeekASRProvider,
    DeepSeekCorrectionProvider | None,
    DeepSeekCorrectionProvider | None,
    dict[RuntimeServiceKey, StoredRuntimeVersion],
    SharedCredentialVersion,
]:
    correction_pilot = deployment.correction_pilot
    reading_pilot = deployment.reading_layout_pilot
    real_correction = None
    real_reading = None
    installation, runtime_configs, shared_credential = await prepare_runtime(
        database, cipher, deployment
    )
    key = open_shared_credential(shared_credential, cipher, installation)
    asr = runtime_configs["deepseek.asr"]
    values = asr.values
    assert values.rate_per_hour is not None
    assert values.preprocessing is not None
    real_asr = DeepSeekASRProvider(
        deployment.media_dir,
        key,
        rate_per_hour=values.rate_per_hour,
        price_version=values.price_version,
        preprocessing=values.preprocessing,
        endpoint=values.endpoint,
        model_id=values.model_id,
    )
    if correction_pilot or reading_pilot:
        flash = runtime_configs["deepseek.flash"]
        prices = {
            "price_version": flash.values.price_version,
            "input_per_million": flash.values.input_per_million,
            "output_per_million": flash.values.output_per_million,
        }
        if correction_pilot is not None:
            correction_pilot = correction_pilot.model_copy(update=prices)
            real_correction = DeepSeekCorrectionProvider(
                key,
                correction_pilot,
                endpoint=flash.values.endpoint,
                model_id=flash.values.model_id,
                tariff=flash.values.tariff,
            )
        if reading_pilot is not None:
            reading_pilot = reading_pilot.model_copy(update=prices)
            real_reading = DeepSeekCorrectionProvider(
                key,
                reading_pilot,
                endpoint=flash.values.endpoint,
                model_id=flash.values.model_id,
                tariff=flash.values.tariff,
            )
    return real_asr, real_correction, real_reading, runtime_configs, shared_credential


async def watch_versions(
    control: WorkerControl,
    database: Database,
    cipher: CredentialCipher,
    deployment: DeploymentSettings,
    current: dict[str, int],
    batch: bool,
) -> None:
    instance = socket.gethostname()
    while True:
        try:
            if control.accepting():
                async with database.session_factory.begin() as db:
                    target = await published(db)
                    await report(db, instance, batch, current, "running")
                # 只对本实例实际承载的模型及已授权的新 Pro 配置作出响应。
                keys = set(current)
                if deployment.pro_authorized and "deepseek.pro" in target:
                    keys.add("deepseek.pro")
                if any(current.get(k) != target.get(k) for k in keys):
                    install, versions, credential = await prepare_runtime(
                        database, cipher, deployment
                    )
                    open_shared_credential(credential, cipher, install)
                    selected = {str(k): v.revision for k, v in versions.items()}
                    selected[SHARED] = credential.revision
                    async with database.session_factory.begin() as db:
                        if not all(selected.get(k) == target.get(k) and k in target for k in keys):
                            await report(db, instance, batch, current, "busy")
                        elif control.accepting() and await claim_switch(
                            db, instance, batch, current, target
                        ):
                            # 先提交互斥标记，再请求消费者正常退出。部署排空优先。
                            await db.commit()
                            control.reload_when_drained()
            elif control.reloading:
                async with database.session_factory.begin() as db:
                    await report(db, instance, batch, current, "switching")
        except Exception:
            # 预检失败不打断原消费者。禁止将凭据、异常内容送入日志或回执。
            with suppress(Exception):
                async with database.session_factory.begin() as db:
                    await report(db, instance, batch, current, "failed")
        await asyncio.sleep(10)


async def run_worker() -> None:
    loop = asyncio.get_running_loop()
    stopping = False
    control = WorkerControl()

    def stop() -> None:
        nonlocal stopping
        stopping = True
        control.terminate()

    async with AsyncExitStack() as signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop)
            signals.callback(loop.remove_signal_handler, sig)
        while not stopping:
            async with AsyncExitStack() as lifetime:
                await _run_worker(control, lifetime)
            if stopping or not control.reloading:
                return
            control = WorkerControl()


async def _run_worker(control: WorkerControl, lifetime: AsyncExitStack) -> None:
    context = await RuntimeContext.build(Role.WORKER)
    lifetime.push_async_callback(context.close)
    if control.is_closing():
        return
    config = runtime_config_from_environment()
    await require_recovery_marker(
        context.database,
        schema_revision=CURRENT_MIGRATION_REVISION,
        business_tables=EXPECTED_BUSINESS_TABLES,
    )
    if control.is_closing():
        return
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
    requested_queues = [
        item.strip()
        for item in os.environ.get("FININTEL_WORKER_QUEUES", "").split(",")
        if item.strip()
    ]
    real_asr = None
    real_correction = None
    real_reading = None
    runtime_configs = None
    shared_credential = None
    correction_pilot = deployment.correction_pilot
    reading_pilot = deployment.reading_layout_pilot
    if context.settings.runtime.mode == "live_asr":
        assert context.provider_cipher is not None
        (
            real_asr,
            real_correction,
            real_reading,
            runtime_configs,
            shared_credential,
        ) = await load_managed_providers(context.database, context.provider_cipher, deployment)
        for provider in (real_asr, real_correction, real_reading):
            if provider is not None:
                lifetime.push_async_callback(provider.close)
        if control.is_closing():
            return
        if real_correction:
            assert isinstance(real_correction.pilot, CorrectionPilot)
            correction_pilot = real_correction.pilot
        if real_reading:
            assert isinstance(real_reading.pilot, ReadingLayoutPilot)
            reading_pilot = real_reading.pilot
    real_pro = None
    pilot = correction_pilot or reading_pilot
    if (
        deployment.pro_authorized
        and runtime_configs
        and "deepseek.pro" in runtime_configs
        and pilot
    ):
        assert context.provider_cipher is not None
        assert shared_credential is not None

        pro = runtime_configs["deepseek.pro"].values
        real_pro = DeepSeekCorrectionProvider(
            open_shared_credential(
                shared_credential, context.provider_cipher, await installation_id(context.database)
            ),
            pilot.model_copy(
                update={
                    "price_version": pro.price_version,
                    "input_per_million": pro.input_per_million,
                    "output_per_million": pro.output_per_million,
                }
            ),
            endpoint=pro.endpoint,
            model_id=pro.model_id,
            tariff=pro.tariff,
        )
        lifetime.push_async_callback(real_pro.close)
        if control.is_closing():
            return
    real_sessions = deployment.asr_sessions if real_asr else ()
    worker, stack = await build_application_worker(
        database=context.database,
        queue_database_url=queue_database_url(context.settings),
        config=config,
        config_dir=context.settings.deployment.config_dir,
        budget_limits=budget_limits,
        real_asr=real_asr,
        analysis_pilot=deployment.analysis_pilot,
        real_sessions=real_sessions,
        next_live=deployment.asr_next_live,
        account_mode=deployment.asr_accounts,
        real_correction=real_correction,
        real_reading=real_reading,
        real_pro=real_pro,
        runtime_configs=runtime_configs,
        shared_credential=shared_credential,
        pro_loaded_state=_pro_loaded_marker_state(real_pro, requested_queues),
    )
    if control.is_closing():
        return
    if deployment.asr_accounts:
        from finintel.live_policy import enable_standard_processing

        async with context.database.session_factory.begin() as db:
            await enable_standard_processing(db)
        if control.is_closing():
            return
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

    if requested_queues:
        unknown = set(requested_queues) - set(config.queues.queues)
        if unknown:
            raise ValueError("Worker 队列未登记")
    queues = requested_queues or list(config.queues.queues)
    concurrency = int(
        os.environ.get(
            "FININTEL_WORKER_CONCURRENCY",
            str(max(config.queues.queues[name].concurrency for name in queues)),
        )
    )
    if not 1 <= concurrency <= 32:
        raise ValueError("Worker 并发超出允许范围")

    def consumer(worker_id: str) -> Worker:
        return _QueueWorker(
            app=worker.app,
            queues=queues,
            concurrency=concurrency,
            name=worker_id,
            wait=True,
            listen_notify=True,
            fetch_job_polling_interval=fetch_poll_interval(queues),
            update_heartbeat_interval=config.queues.limits.heartbeat_seconds,
            stalled_worker_timeout=max(3.0, config.queues.limits.heartbeat_seconds * 3),
            install_signal_handlers=False,
            shutdown_graceful_timeout=None,
            delete_jobs="never",
        )

    worker.app.perform_import_paths()  # type: ignore[no-untyped-call]
    heartbeat_task = asyncio.create_task(heartbeat_loop())
    watcher = None
    if runtime_configs and shared_credential and context.provider_cipher:
        current = {str(k): v.revision for k, v in runtime_configs.items()}
        if not real_correction and not real_reading:
            current.pop("deepseek.flash", None)
        if not real_pro:
            current.pop("deepseek.pro", None)
        current[SHARED] = shared_credential.revision
        watcher = asyncio.create_task(
            watch_versions(
                control,
                context.database,
                context.provider_cipher,
                deployment,
                current,
                requested_queues == ["batch_analysis"],
            )
        )
    try:
        # 专用批处理进程不运行扫描器，只消费已经由主 Worker 排入的任务。
        if os.environ.get("FININTEL_WORKER_MAINTENANCE", "1") == "0":
            async with worker.app.open_async():
                await control.serve(consumer)
            return
        async with (
            worker.app.open_async(),
            live_maintenance(
                worker.runtime,
                stack.providers,
                context.settings.deployment.media_dir,
                recovery=RecoveryManager(
                    context.database,
                    worker.runtime,
                    ProcrastinateGateway(queue_database_url(context.settings), app=worker.app),
                    dispatch_reconcile_seconds=config.queues.limits.dispatch_reconcile_seconds,
                ),
                analysis=AnalysisHandler(stack, deployment.analysis_pilot)
                if deployment.analysis_pilot
                else None,
                real_asr_sessions=real_sessions,
                next_live=deployment.asr_next_live,
                account_mode=deployment.asr_accounts,
                correction_pilot=correction_pilot,
                reading_layout_pilot=reading_pilot,
                correction_seed_path=deployment.config_dir / "ai/correction-glossary.yaml",
                notification_dsn=queue_database_url(context.settings),
            ),
        ):
            await control.serve(consumer)
    finally:
        if watcher:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        heartbeat_path.unlink(missing_ok=True)


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
