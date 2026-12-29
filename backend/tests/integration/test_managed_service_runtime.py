"""独立临时 PG17：管理中心迁移、凭据轮换和 Worker 实际配置读取，零网络调用。"""

import asyncio
import hashlib
import json
import os
import socket
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from sqlalchemy import delete, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.models import ProviderCapability
from finintel.ai.service_admin import build_service_admin_router
from finintel.ai.service_policy import external_admission
from finintel.ai.service_runtime import runtime_state
from finintel.ai.worker_versions import SHARED, claim_switch, published, report
from finintel.auth.platform_sessions import installation_id
from finintel.config.models import CorrectionPilot, DeploymentSettings, Role
from finintel.db.models import AgentRun, AuditLog, ProviderConfig, Setting, Task, TaskAttempt
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import (
    build_application_worker,
    load_managed_providers,
    watch_versions,
)
from finintel.entrypoints.worker_control import WorkerControl
from finintel.runtime.config import load_runtime_config
from finintel.secret_store.crypto import (
    AADContext,
    CredentialCipher,
    CredentialDecryptionError,
    EncryptedSecret,
)
from finintel.secret_store.keys import KeyMaterial, KeyRing, KeyRingDocument

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _tariff(peak_input: str, peak_output: str) -> dict[str, object]:
    return {
        "effective_from": "2026-12-01T00:00:00+08:00",
        "timezone": "Asia/Shanghai",
        "peak_weekdays": [1, 2, 3, 4, 5],
        "peak_windows": [
            {"start": "09:00", "end": "12:00"},
            {"start": "14:00", "end": "18:00"},
        ],
        "public_holidays": ["2026-10-01"],
        "peak": {
            "cache_hit_input_per_million": "0.1",
            "cache_miss_input_per_million": peak_input,
            "output_per_million": peak_output,
        },
        "off_peak": {
            "cache_hit_input_per_million": "0.05",
            "cache_miss_input_per_million": str(Decimal(peak_input) / 2),
            "output_per_million": str(Decimal(peak_output) / 2),
        },
    }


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

    async def start(settings: DeploymentSettings, *, build: bool = True) -> tuple[object, ...]:
        asr, flash, reading, versions, shared = await load_managed_providers(
            database, cipher, settings
        )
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
                    shared_credential=shared,
                )
                assert stack.providers.registration(ProviderCapability.ASR).provider is asr
                async with database.session_factory.begin() as db:
                    current = {str(k): v.revision for k, v in versions.items()}
                    current[SHARED] = shared.revision
                    for i in range(3):
                        await report(db, str(i), bool(i), current, "running")
                    target = await published(db)
                    assert not await claim_switch(db, "0", False, current, {})
                    assert await claim_switch(db, "0", False, current, target)
                    assert not await claim_switch(db, "1", True, current, target)
                    await report(db, "0", False, current, "running")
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

        # Recreate a pre-upgrade database with separate encrypted service envelopes.
        install = await installation_id(database)
        async with database.session_factory.begin() as db:
            await db.execute(
                delete(Setting).where(
                    Setting.key.startswith("external_services.credentials.deepseek.")
                )
            )
            old_rows = list(
                await db.scalars(
                    select(Setting).where(
                        Setting.key.endswith(".published"),
                        Setting.key.startswith("external_services.runtime."),
                    )
                )
            )
            for row in old_rows:
                service_key = row.value["key"]
                ref = uuid4()
                key = b"fixture-old-key" if service_key == "deepseek.asr" else b"fixture-other-key"
                envelope = (
                    cipher.seal(
                        key, AADContext(install, str(ref), f"external-service:{service_key}")
                    )
                    .to_storage()
                    .decode()
                )
                row.value = {**row.value, "credential_ref": str(ref), "envelope": envelope}
        with pytest.raises(ValueError, match="旧服务密钥不一致"):
            await start(deployment, build=False)
        async with database.session_factory.begin() as db:
            flash_row = await db.scalar(
                select(Setting).where(
                    Setting.key == "external_services.runtime.deepseek.flash.published"
                )
            )
            assert flash_row is not None
            ref = uuid4()
            envelope = (
                cipher.seal(
                    b"fixture-old-key",
                    AADContext(install, str(ref), "external-service:deepseek.flash"),
                )
                .to_storage()
                .decode()
            )
            flash_row.value = {**flash_row.value, "credential_ref": str(ref), "envelope": envelope}
        migrated = await start(deployment)
        assert migrated == initial

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = "/external-services/financial-credentials"
            states = (await client.get(path)).json()
            assert all(v["local_readable"] is None for v in states)
            assert {v["provider"]: v["revision"] for v in states} == {
                "hithink": 0,
                "tushare": 0,
                "longbridge": 0,
            }
            for provider, fields in (
                ("hithink", {"API Key": "fixture-fin-a"}),
                ("tushare", {"Pro Token": "fixture-fin-b"}),
                (
                    "longbridge",
                    {
                        "App Key": "fixture-fin-c",
                        "App Secret": "fixture-fin-d",
                        "Access Token": "fixture-fin-e",
                    },
                ),
            ):
                payload = {"provider": provider, "base_revision": 0, "fields": fields}
                headers = {"Idempotency-Key": str(uuid4())}
                saved = await client.post(path, json=payload, headers=headers)
                assert saved.status_code == 200
                assert saved.json()["revision"] == 1
                assert "fixture-fin" not in saved.text
                assert (
                    await client.post(path, json=payload, headers=headers)
                ).json() == saved.json()
                assert (
                    await client.post(path, json=payload, headers={"Idempotency-Key": str(uuid4())})
                ).status_code == 409
                async with database.session() as db:
                    stored = await db.scalar(
                        select(Setting).where(
                            Setting.key == f"external_services.credentials.{provider}.published"
                        )
                    )
                    assert stored
                    assert "fixture-fin" not in json.dumps(stored.value)
                    ref = stored.value["credential_ref"]
                    encrypted = EncryptedSecret.from_storage(stored.value["envelope"].encode())
                    assert (
                        json.loads(
                            cipher.open(
                                encrypted, AADContext(install, ref, f"external-provider:{provider}")
                            )
                        )
                        == fields
                    )
                    with pytest.raises(CredentialDecryptionError):
                        cipher.open(
                            encrypted, AADContext(install, ref, "external-provider:deepseek")
                        )
            bad = {
                "provider": "longbridge",
                "base_revision": 1,
                "fields": {"App Key": "incomplete"},
            }
            assert (
                await client.post(path, json=bad, headers={"Idempotency-Key": str(uuid4())})
            ).status_code == 422
            rotation = {
                "provider": "tushare",
                "base_revision": 1,
                "fields": {"Pro Token": "fixture-fin-rotated"},
            }
            assert (
                await client.post(path, json=rotation, headers={"Idempotency-Key": str(uuid4())})
            ).status_code == 200
            results = await client.get(path)
            assert "fixture-fin" not in results.text
            assert "envelope" not in results.text
            assert all(v["local_readable"] is True for v in results.json())
            assert {v["provider"]: v["revision"] for v in results.json()} == {
                "hithink": 1,
                "tushare": 2,
                "longbridge": 1,
            }
            async with database.session_factory.begin() as db:
                setting_key = "external_services.credentials.longbridge.published"
                row = (await db.scalars(select(Setting).where(Setting.key == setting_key))).one()
                original = row.value
                row.value = {**original, "envelope": "fixture-fin-damaged"}
            try:
                broken = await client.get(path)
                assert broken.status_code == 200
                assert "fixture-fin" not in broken.text
                assert {v["provider"]: v["local_readable"] for v in broken.json()} == {
                    "hithink": True,
                    "tushare": True,
                    "longbridge": False,
                }
            finally:
                async with database.session_factory.begin() as db:
                    row = (
                        await db.scalars(select(Setting).where(Setting.key == setting_key))
                    ).one()
                    row.value = original
            response = await client.get("/external-services/runtime-config")
            assert response.status_code == 200
            assert "envelope" not in response.text
            assert "fixture-old-key" not in response.text
            config = {item["key"]: item for item in response.json()}
            assert all(item["loaded_revision"] == 1 for item in config.values())

            async def publish(
                key: str, body: dict[str, object], idem: str | None = None
            ) -> httpx.Response:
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
            }
            idem = str(uuid4())
            result = await publish("deepseek.asr", rotated, idem)
            assert result.status_code == 200, result.text
            assert result.json()["revision"] == 2
            assert "envelope" not in result.text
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
                    "tariff": _tariff("3", "8"),
                },
            }
            assert (
                await publish("deepseek.flash", {**flash_body, "api_key": "fixture-per-service"})
            ).status_code == 409
            assert (await publish("deepseek.flash", flash_body)).status_code == 200
            pro_body = {
                "base_revision": 0,
                "values": {
                    **flash["values"],
                    "model_id": "deepseek-v4-pro",
                    "price_version": "fixture-pro",
                    "input_per_million": "5",
                    "output_per_million": "27",
                    "tariff": _tariff("5", "27"),
                },
            }
            assert (await publish("deepseek.pro", pro_body)).status_code == 200
            assert (await publish("deepseek.pro", pro_body)).status_code == 409
            config_after = {
                item["key"]: item
                for item in (await client.get("/external-services/runtime-config")).json()
            }
            assert config_after["deepseek.pro"]["loaded_revision"] is None
            assert config_after["deepseek.flash"]["published"]["values"]["input_per_million"] == "3"
            assert (
                config_after["deepseek.flash"]["published"]["values"]["tariff"]["peak"][
                    "cache_miss_input_per_million"
                ]
                == "3"
            )
            shared_path = "/external-services/deepseek-credential"
            shared_before = (await client.get(shared_path)).json()
            assert shared_before["published_revision"] == shared_before["loaded_revision"] == 1
            key_body = {"base_revision": 1, "api_key": "fixture-new-shared"}
            shared_idem = str(uuid4())
            headers = {"Idempotency-Key": shared_idem}
            key_result = await client.post(shared_path, json=key_body, headers=headers)
            assert key_result.status_code == 200
            assert key_result.json()["published_revision"] == 2
            assert key_result.json()["loaded_revision"] == 1
            assert "fixture-new-shared" not in key_result.text
            assert (
                await client.post(shared_path, json=key_body, headers=headers)
            ).json() == key_result.json()
            assert (
                await client.post(
                    shared_path, json={**key_body, "api_key": "other-fixture"}, headers=headers
                )
            ).status_code == 409

            assert isinstance(rotated["values"], dict)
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
            assert selected[4:7] == ("3", "Bearer fixture-old-key", "Bearer fixture-old-key")
            async with database.session_factory.begin() as db:
                task = await db.get(Task, waiting)
                assert task is not None
                task.state = "CANCELLED"
            review = uuid4()
            async with database.session_factory.begin() as db:
                db.add(
                    Task(
                        id=review,
                        kind="prompt.test.correction",
                        content_id=content,
                        state="WAITING_BUDGET",
                        idempotency_key=str(review),
                        input_manifest={"external_side_effects": True},
                    )
                )
            deferred = await start(no_legacy)

            async def tick() -> bool:
                control = Mock(spec=WorkerControl)
                control.accepting.return_value = True

                async def stop(_: float) -> None:
                    raise asyncio.CancelledError

                with (
                    patch("finintel.entrypoints.worker.asyncio.sleep", stop),
                    pytest.raises(asyncio.CancelledError),
                ):
                    await watch_versions(
                        control,
                        database,
                        cipher,
                        no_legacy,
                        {SHARED: 1, "deepseek.asr": 2, "deepseek.flash": 2},
                        False,
                    )
                return bool(control.reload_when_drained.called)

            assert not await tick()
            assert deferred[:2] == (2, 2)
            assert deferred[5:7] == ("Bearer fixture-old-key", "Bearer fixture-old-key")
            async with database.session_factory.begin() as db:
                task = await db.get(Task, review)
                assert task is not None
                task.state = "CANCELLED"
            assert await tick()
            async with database.session_factory.begin() as db:
                await db.execute(
                    delete(Setting).where(
                        Setting.key == "external_services.worker." + socket.gethostname()
                    )
                )
            selected = await start(no_legacy)
            assert selected[:5] == (2, 2, "0.7", "pcm16-v1", "3")
            assert selected[5:] == (
                "Bearer fixture-new-shared",
                "Bearer fixture-new-shared",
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
            assert rolled_back[5:7] == ("Bearer fixture-new-shared", "Bearer fixture-new-shared")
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
                refs = list(
                    await db.scalars(
                        select(ProviderConfig.secret_ref).where(
                            ProviderConfig.provider == "deepseek",
                        )
                    )
                )
                assert len(refs) == 2
                assert refs[0] == refs[1]
                assert refs[0] is not None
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
                run = await db.get(AgentRun, run_id)
                assert run is not None
                run.model_snapshot = {
                    **run.model_snapshot,
                    "runtime_revision": 3,
                    "credential_revision": 1,
                }
                await db.flush()
                admission = await external_admission(db, run_id)
                assert admission is not None
                assert admission.blocked_reason == "external_credential_stale"

                audit = list(
                    await db.scalars(
                        select(AuditLog.changes).where(
                            AuditLog.operation.in_(
                                (
                                    "external_services.financial_credential_published",
                                    "external_services.runtime_published",
                                    "external_services.deepseek_credential_published",
                                )
                            ),
                        )
                    )
                )
                serialized = json.dumps(audit, default=str)
                assert "fixture-fin" not in serialized
                assert "fixture-new-shared" not in serialized
                assert "fixture-per-service" not in serialized
                assert "envelope" not in serialized
    finally:
        await database.dispose()
