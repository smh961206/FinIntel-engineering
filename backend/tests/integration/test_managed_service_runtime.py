"""独立临时 PG17：管理中心迁移、凭据轮换和 Worker 实际配置读取，零网络调用。"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.models import ProviderCapability
from finintel.ai.service_admin import build_service_admin_router
from finintel.ai.service_policy import external_admission
from finintel.ai.service_runtime import runtime_state
from finintel.config.models import CorrectionPilot, DeploymentSettings, Role
from finintel.db.models import AgentRun, AuditLog, ProviderConfig, Setting, Task, TaskAttempt
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker, load_managed_providers
from finintel.runtime.config import load_runtime_config
from finintel.secret_store.crypto import CredentialCipher
from finintel.secret_store.keys import KeyMaterial, KeyRing, KeyRingDocument

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_managed_runtime_migration(tmp_path: Path) -> None:
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    _, content, session = await create_live(database)
    key_file = tmp_path / "fixture-key"
    key_file.write_text("fixture-old-key")
    key_file.chmod(0o400)
    cipher = CredentialCipher(
        KeyRing(
            KeyRingDocument(
                active_key_id="test",
                keys=(KeyMaterial(key_id="test", key=b"x" * 32),),
            )
        )
    )
    deployment = DeploymentSettings(
        role=Role.WORKER,
        config_dir=ROOT / "config",
        database_host="localhost",
        database_port=5432,
        database_name="finintel",
        database_user="finintel_app",
        database_password_file=tmp_path / "db",
        provider_key_file=tmp_path / "provider",
        media_dir=tmp_path,
        model_dir=tmp_path,
        export_dir=tmp_path,
        backup_dir=tmp_path,
        heartbeat_file=tmp_path / "heartbeat",
        asr_api_key_file=key_file,
        asr_sessions=(session,),
        asr_rate_per_hour="0.50",
        asr_price_version="fixture",
        asr_preprocessing="gain-v1",
        correction_pilot=CorrectionPilot(
            session_id=session,
            limit_cny="0.5",
            max_calls=4,
            price_version="correction-fixture",
            input_per_million="2",
            output_per_million="8",
        ),
    )
    app = FastAPI()

    async def allow() -> None:
        pass

    app.include_router(
        build_service_admin_router(
            database,
            lambda value: hashlib.sha256(value).hexdigest(),
            require_session=allow,
            require_csrf=allow,
            provider_cipher=cipher,
        )
    )

    async def start(settings: DeploymentSettings, *, build: bool = True):
        asr, flash, reading, versions = await load_managed_providers(database, cipher, settings)
        assert flash is not None
        assert reading is None
        try:
            if build:
                _, stack = await build_application_worker(
                    database=database,
                    queue_database_url=os.environ["M004_APP_SYNC_DSN"],
                    config=load_runtime_config(ROOT),
                    config_dir=ROOT / "config",
                    budget_limits=FAKE_BUDGET_LIMITS,
                    real_asr=asr,
                    real_sessions=(session,),
                    real_correction=flash,
                    runtime_configs=versions,
                )
                assert stack.providers.registration(ProviderCapability.ASR).provider is asr
                assert stack.providers.registration_for_role("live_correction").provider is flash
            return (
                versions["deepseek.asr"].revision,
                versions["deepseek.flash"].revision,
                str(asr.rate_per_hour),
                asr.preprocessing,
                flash.pricing["input_per_million"],
                asr.client.headers["Authorization"],
                flash.client.headers["Authorization"],
                flash.pilot.max_calls,
                flash.pilot.session_id,
            )
        finally:
            await asr.close()
            await flash.close()

    try:
        with pytest.raises(ValueError, match="缺少首次迁移价格"):
            await start(
                deployment.model_copy(
                    update={
                        "asr_api_key_file": None,
                        "asr_rate_per_hour": None,
                        "asr_price_version": None,
                    }
                ),
                build=False,
            )
        initial = await start(deployment)
        assert initial[:5] == (1, 1, "0.50", "gain-v1", "2")
        assert initial[5:7] == ("Bearer fixture-old-key", "Bearer fixture-old-key")
        async with database.session() as db:
            rows = list(
                await db.scalars(
                    select(Setting.value).where(
                        Setting.key.startswith("external_services.runtime.")
                    )
                )
            )
            assert "fixture-old-key" not in json.dumps(rows, default=str)
            assert len(await runtime_state(db)) == 2

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/external-services/runtime-config")
            assert response.status_code == 200
            assert "envelope" not in response.text
            assert "fixture-old-key" not in response.text
            config = {item["key"]: item for item in response.json()}
            assert all(item["loaded_revision"] == 1 for item in config.values())

            async def publish(key: str, body: dict, idem: str | None = None):
                return await client.post(
                    f"/external-services/runtime-config/{key}",
                    json=body,
                    headers={"Idempotency-Key": idem or str(uuid4())},
                )

            asr = config["deepseek.asr"]["published"]
            flash = config["deepseek.flash"]["published"]
            rotated = {
                "base_revision": 1,
                "values": {
                    **asr["values"],
                    "rate_per_hour": "0.7",
                    "price_version": "asr-v2",
                    "preprocessing": "pcm16-v1",
                },
                "api_key": "fixture-new-asr",
            }
            idem = str(uuid4())
            result = await publish("deepseek.asr", rotated, idem)
            assert result.status_code == 200, result.text
            assert result.json()["revision"] == 2
            assert "fixture-new-asr" not in result.text
            assert (await publish("deepseek.asr", rotated, idem)).json() == result.json()
            assert (
                await publish("deepseek.asr", {**rotated, "api_key": "another-fixture"}, idem)
            ).status_code == 409
            assert (await publish("deepseek.asr", rotated)).status_code == 409
            flash_body = {
                "base_revision": 1,
                "values": {
                    **flash["values"],
                    "input_per_million": "3",
                    "price_version": "flash-v2",
                },
                "api_key": "fixture-new-flash",
            }
            assert (await publish("deepseek.flash", flash_body)).status_code == 200
            bad = {
                **rotated,
                "base_revision": 2,
                "values": {**rotated["values"], "endpoint": "https://example.invalid"},
            }
            assert (await publish("deepseek.asr", bad)).status_code == 422
            waiting = uuid4()
            fake_reading = uuid4()
            async with database.session_factory.begin() as db:
                db.add(
                    Task(
                        id=waiting,
                        kind="live_segment.asr",
                        content_id=content,
                        state="WAITING_BUDGET",
                        idempotency_key=str(waiting),
                        input_manifest={
                            "semantic_inputs": {"signature": "pcm16-v1:deepseek:fixture"}
                        },
                    )
                )
            async with database.session_factory.begin() as db:
                db.add(
                    Task(
                        id=fake_reading,
                        kind="transcript.reading_layout",
                        content_id=content,
                        state="PENDING",
                        idempotency_key=str(fake_reading),
                        input_manifest={"external_side_effects": False},
                    )
                )
            assert deployment.correction_pilot is not None
            no_legacy = deployment.model_copy(
                update={
                    "asr_api_key_file": None,
                    "asr_rate_per_hour": None,
                    "asr_price_version": None,
                    "correction_pilot": deployment.correction_pilot.model_copy(
                        update={
                            "price_version": None,
                            "input_per_million": None,
                            "output_per_million": None,
                        }
                    ),
                }
            )
            selected = await start(no_legacy)
            assert selected[:2] == (1, 2)
            assert selected[4:7] == ("3", "Bearer fixture-old-key", "Bearer fixture-new-flash")
            async with database.session_factory.begin() as db:
                task = await db.get(Task, waiting)
                assert task is not None
                task.state = "CANCELLED"
            selected = await start(no_legacy)
            assert selected[:5] == (2, 2, "0.7", "pcm16-v1", "3")
            assert selected[5:] == (
                "Bearer fixture-new-asr",
                "Bearer fixture-new-flash",
                4,
                session,
            )
            # Historical parameter rollback is a new version and keeps the current secret.
            rollback = await publish(
                "deepseek.asr",
                {
                    "base_revision": 2,
                    "values": asr["values"],
                },
            )
            assert rollback.status_code == 200
            assert rollback.json()["revision"] == 3
            rolled_back = await start(no_legacy)
            assert rolled_back[:5] == (3, 2, "0.50", "gain-v1", "3")
            assert rolled_back[5] == "Bearer fixture-new-asr"
            async with database.session_factory.begin() as db:
                registry = await db.scalar(
                    select(ProviderConfig).where(
                        ProviderConfig.provider == "deepseek",
                        ProviderConfig.capability == "asr",
                        ProviderConfig.model_id == "deepseek-tools-asr",
                    )
                )
                assert registry is not None
                assert registry.config["runtime_revision"] == "3"
                attempt_id = uuid4()
                db.add(
                    TaskAttempt(
                        id=attempt_id,
                        task_id=waiting,
                        dispatch_generation=0,
                        attempt_no=1,
                        fence=1,
                        state="SUCCEEDED",
                    )
                )
                await db.flush()
                run_id = uuid4()
                db.add(
                    AgentRun(
                        id=run_id,
                        task_attempt_id=attempt_id,
                        provider_config_id=registry.id,
                        agent_kind="asr",
                        state="RUNNING",
                        input_manifest={},
                        model_snapshot={
                            "provider": "deepseek",
                            "model_id": "deepseek-tools-asr",
                            "runtime_revision": 2,
                            "simulated": False,
                        },
                    )
                )
                await db.flush()
                admission = await external_admission(db, run_id)
                assert admission is not None
                assert admission.blocked_reason == "external_runtime_config_stale"

                audit = list(
                    await db.scalars(
                        select(AuditLog.changes).where(
                            AuditLog.operation == "external_services.runtime_published",
                        )
                    )
                )
                serialized = json.dumps(audit, default=str)
                assert "fixture-new-asr" not in serialized
                assert "fixture-new-flash" not in serialized
                assert "envelope" not in serialized
    finally:
        await database.dispose()
