"""管理中心运行版本的离线加载回归。仅使用合成设置和内存会话。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai import service_runtime as runtime
from finintel.ai.deepseek_pricing import calculate_chat_cost
from finintel.ai.models import ProviderCapability
from finintel.ai.providers import ProviderRegistry
from finintel.ai.service_runtime import (
    RuntimeServiceKey,
    RuntimeServiceValues,
    SharedCredentialVersion,
    StoredRuntimeVersion,
)
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.entrypoints import worker

NOW = datetime(2026, 12, 28, tzinfo=UTC)
ASR, FLASH, PRO = runtime.SERVICE_KEYS
LOADED: dict[RuntimeServiceKey, int] = {ASR: 2, FLASH: 4, PRO: 6}
SHARED = "external_services.credentials.deepseek."


def version(key: RuntimeServiceKey, revision: int) -> StoredRuntimeVersion:
    if key == ASR:
        values = RuntimeServiceValues(
            endpoint="https://api.deepseek.com/v1/tools/asr",
            model_id="deepseek-tools-asr",
            price_version=f"asr-{revision}",
            rate_per_hour=Decimal(revision),
            preprocessing="gain-v1" if revision > 2 else "pcm16-v1",
        )
    else:
        values = RuntimeServiceValues(
            endpoint="https://api.deepseek.com/chat/completions",
            model_id="deepseek-flash" if key == FLASH else "deepseek-v4-pro",
            price_version=f"chat-{revision}",
            input_per_million=Decimal(revision),
            output_per_million=Decimal(revision * 2),
        )
    return StoredRuntimeVersion(key=key, revision=revision, published_at=NOW, values=values)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, object]]:
    records: dict[str, dict[str, object]] = {}
    for service, old in LOADED.items():
        records[runtime._key(service, "loaded")] = {"revision": old}
        records[runtime._key(service, f"version.{old}")] = version(service, old).model_dump(
            mode="json"
        )
        records[runtime._key(service, "published")] = version(service, old + 1).model_dump(
            mode="json"
        )
    records[SHARED + "loaded"] = {"revision": 8}
    for name, revision in (("version.8", 8), ("published", 9)):
        records[SHARED + name] = SharedCredentialVersion(
            revision=revision, published_at=NOW, credential_ref=uuid4(), envelope="fixture"
        ).model_dump(mode="json")

    async def read(_db: object, name: str) -> dict[str, object] | None:
        return records.get(name)

    monkeypatch.setattr(runtime, "installation_id", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(runtime, "policies_lock", AsyncMock())
    monkeypatch.setattr(runtime, "_setting", read)
    monkeypatch.setattr(
        runtime, "_set", AsyncMock(side_effect=AssertionError("选版不应提前写加载标记"))
    )
    monkeypatch.setattr(
        runtime, "read_private_text", MagicMock(side_effect=AssertionError("禁止读取文件"))
    )
    return records


@pytest.mark.parametrize("busy", [(), (ASR,), (FLASH,), (PRO,), (FLASH, PRO), (ASR, FLASH, PRO)])
def test_select_loaded_versions_until_drained(
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, dict[str, object]],
    busy: tuple[RuntimeServiceKey, ...],
) -> None:
    pending = set(busy)
    before = deepcopy(settings)
    database = MagicMock()
    deployment = MagicMock(pro_authorized=True)

    async def has_pending(_db: object, key: RuntimeServiceKey) -> bool:
        return key in pending

    monkeypatch.setattr(runtime, "pending_tasks", has_pending)
    _, selected, shared = asyncio.run(runtime.prepare_runtime(database, MagicMock(), deployment))
    assert selected == {
        k: version(k, old if k in pending else old + 1) for k, old in LOADED.items()
    }
    assert shared.revision == (8 if busy else 9)
    pending.clear()
    _, fresh, rotated = asyncio.run(runtime.prepare_runtime(database, MagicMock(), deployment))
    assert fresh == {k: version(k, old + 1) for k, old in LOADED.items()}
    assert rotated.revision == 9
    assert settings == before
    state = asyncio.run(runtime.shared_credential_state(MagicMock()))
    assert state.loaded_revision == 8
    assert state.published_revision == 9


@pytest.mark.parametrize(
    "missing",
    [runtime._key(k, f"version.{old}") for k, old in LOADED.items()] + [SHARED + "version.8"],
)
def test_missing_loaded_history_cannot_rebind_to_latest(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, dict[str, object]], missing: str
) -> None:
    del settings[missing]
    monkeypatch.setattr(runtime, "pending_tasks", AsyncMock(return_value=True))
    with pytest.raises(ValueError, match="版本缺失"):
        asyncio.run(
            runtime.prepare_runtime(MagicMock(), MagicMock(), MagicMock(pro_authorized=True))
        )


def test_published_pro_does_not_override_authorization(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, dict[str, object]]
) -> None:
    monkeypatch.setattr(runtime, "pending_tasks", AsyncMock(return_value=False))
    _, selected, _ = asyncio.run(
        runtime.prepare_runtime(MagicMock(), MagicMock(), MagicMock(pro_authorized=False))
    )
    assert selected == {ASR: version(ASR, 3), FLASH: version(FLASH, 5)}
    assert settings[runtime._key(PRO, "loaded")] == {"revision": 6}


def test_worker_registers_selected_versions_with_one_shared_revision(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, dict[str, object]]
) -> None:
    database = MagicMock()
    db = database.session_factory.begin.return_value.__aenter__.return_value
    rows = {key: MagicMock(id=uuid4(), active=True) for key in LOADED}
    db.scalar = AsyncMock(side_effect=[rows[FLASH], rows[PRO], rows[ASR]])
    db.execute = AsyncMock()
    session = uuid4()
    deployment = MagicMock(
        pro_authorized=True,
        media_dir=Path("unused"),
        correction_pilot=CorrectionPilot(session_id=session, limit_cny=Decimal(1), max_calls=2),
        reading_layout_pilot=ReadingLayoutPilot(
            session_id=session, limit_cny=Decimal(1), max_calls=2
        ),
    )

    # 只有 ASR 在途。聊天服务可切换价格版本，三路凭据仍须保持旧版。
    async def busy(_db: object, key: RuntimeServiceKey) -> bool:
        return key == ASR

    monkeypatch.setattr(runtime, "pending_tasks", busy)
    opaque = object()
    opened = MagicMock(return_value=opaque)
    monkeypatch.setattr(worker, "open_shared_credential", opened)

    def chat(
        key: object, pilot: CorrectionPilot | ReadingLayoutPilot, **kwargs: object
    ) -> MagicMock:
        assert key is opaque
        assert pilot.input_per_million == Decimal("5")
        assert pilot.output_per_million == Decimal("10")
        assert pilot.session_id == session
        return MagicMock(pilot=pilot, pricing={"price_version": pilot.price_version}, **kwargs)

    asr_factory = MagicMock(side_effect=lambda *args, **kwargs: MagicMock(**kwargs))
    monkeypatch.setattr(worker, "DeepSeekASRProvider", asr_factory)
    monkeypatch.setattr(worker, "DeepSeekCorrectionProvider", chat)
    asr, correction, reading, selected, shared = asyncio.run(
        worker.load_managed_providers(database, MagicMock(), deployment)
    )
    assert shared.revision == 8
    assert opened.call_args.args[0] == shared
    assert asr_factory.call_args.args[1] is opaque
    assert asr.preprocessing == "pcm16-v1"
    assert asr.rate_per_hour == Decimal("2")
    assert correction is not None
    assert reading is not None
    assert correction.pilot.price_version == reading.pilot.price_version == "chat-5"
    assert deployment.correction_pilot.price_version is None
    pro = MagicMock(model_id="deepseek-v4-pro", pricing={"price_version": "chat-7"})
    providers = ProviderRegistry()
    stack = MagicMock(providers=providers)
    monkeypatch.setattr(worker, "build_fake_ai_stack", AsyncMock(return_value=stack))
    monkeypatch.setattr(worker, "build_runtime_worker", MagicMock())
    monkeypatch.setattr(worker, "RealCorrectionHandler", MagicMock())
    monkeypatch.setattr(worker, "PromptSeedImporter", MagicMock(return_value=AsyncMock()))
    writes = AsyncMock()
    monkeypatch.setattr(runtime, "_set", writes)
    config = MagicMock()
    config.queues.queues.__getitem__.return_value.concurrency = 1
    asyncio.run(
        worker.build_application_worker(
            database=database,
            queue_database_url="unused",
            config=config,
            config_dir=Path("unused"),
            budget_limits=MagicMock(),
            real_sessions=(session,),
            real_asr=asr,
            real_correction=correction,
            real_reading=reading,
            real_pro=pro,
            runtime_configs=selected,
            shared_credential=shared,
            pro_loaded_state=True,
        )
    )
    registrations = {
        ASR: providers.registration(ProviderCapability.ASR),
        FLASH: providers.registration_for_role("live_correction"),
        PRO: providers.registration_for_role("live_correction.pro"),
    }
    for key, expected in ((ASR, 2), (FLASH, 5), (PRO, 7)):
        item = registrations[key]
        assert item.runtime_revision == expected
        assert item.config_version == selected[key].adapter_version
        assert item.provider_config_id == str(rows[key].id)
        assert item.credential_revision == 8
        assert rows[key].config["price_version"] == selected[key].values.price_version
        writes.assert_any_await(db, runtime._key(key, "loaded"), {"revision": expected})
    assert providers.registration_for_role("live_reading_layout") is registrations[FLASH]
    assert providers.registration_for_role("live_reading_layout.pro") is registrations[PRO]
    writes.assert_any_await(db, SHARED + "loaded", {"revision": 8})
    assert settings[SHARED + "published"]["revision"] == 9


@pytest.mark.parametrize("busy", [ASR, FLASH, PRO])
def test_shared_rotation_preserves_each_chat_tariff_until_drain(
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, dict[str, object]],
    busy: RuntimeServiceKey,
) -> None:
    for key in (FLASH, PRO):
        for rev in (LOADED[key], LOADED[key] + 1):
            settings[runtime._key(key, f"tariff.{rev}")] = {
                "effective_from": "2026-01-01T00:00:00+08:00",
                "peak_windows": [{"start": "09:00", "end": "12:00"}],
                "peak": {
                    "cache_hit_input_per_million": "0.1",
                    "cache_miss_input_per_million": str(rev),
                    "output_per_million": str(2 * rev),
                },
                "off_peak": {
                    "cache_hit_input_per_million": "0.05",
                    "cache_miss_input_per_million": "1",
                    "output_per_million": "2",
                },
            }
    before = deepcopy(settings)
    pending = {busy}

    async def has_pending(_db: object, key: RuntimeServiceKey) -> bool:
        return key in pending

    monkeypatch.setattr(runtime, "pending_tasks", has_pending)
    for drained in (False, True):
        if drained:
            pending.clear()
        _, selected, credential = asyncio.run(
            runtime.prepare_runtime(MagicMock(), MagicMock(), MagicMock(pro_authorized=True))
        )
        assert credential.revision == (9 if drained else 8)
        assert selected[ASR].values.tariff is None
        for key in (FLASH, PRO):
            expected = LOADED[key] + int(key not in pending)
            assert selected[key].revision == expected
            tariff = selected[key].values.tariff
            assert tariff is not None
            cost = calculate_chat_cost(
                tariff,
                input_tokens=1000,
                output_tokens=500,
                cache_hit_input_tokens=0,
                cache_miss_input_tokens=1000,
                sent_at=NOW.replace(hour=1),
                received_at=NOW.replace(hour=1, second=1),
            )
            assert cost.band == "peak"
            assert cost.amount == Decimal(expected) / 500
    assert settings == before
