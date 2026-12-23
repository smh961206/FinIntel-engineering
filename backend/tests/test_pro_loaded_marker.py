import asyncio
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest

from finintel.ai import service_runtime
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.service_runtime import SharedCredentialVersion, mark_shared_loaded
from finintel.entrypoints.worker import _pro_loaded_marker_state


@pytest.mark.parametrize(
    ("has_provider", "queues", "expected"),
    [
        (True, ["batch_analysis"], True),
        (False, [], False),
        (False, ["realtime_analysis", "research"], False),
        (False, ["batch_analysis"], None),
        (False, ["maintenance"], None),
    ],
)
def test_only_pro_capable_worker_changes_shared_loaded_state(
    has_provider: bool, queues: list[str], expected: bool | None
) -> None:
    provider = cast(DeepSeekCorrectionProvider, object()) if has_provider else None
    assert _pro_loaded_marker_state(provider, queues) is expected


@pytest.mark.parametrize("pro_loaded", [None, True, False])
def test_batch_worker_preserves_pro_marker(
    pro_loaded: bool | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: list[tuple[str, dict[str, object]]] = []

    async def lock(_db: object, *, publish: bool = False) -> None:
        assert publish

    async def loaded(_db: object, key: str) -> int | None:
        assert key == "deepseek.pro"
        return 2

    async def setting(_db: object, key: str, value: dict[str, object]) -> None:
        writes.append((key, value))

    class Session:
        async def execute(self, _statement: object) -> None:
            return None

    monkeypatch.setattr(service_runtime, "policies_lock", lock)
    monkeypatch.setattr(service_runtime, "loaded_revision", loaded)
    monkeypatch.setattr(service_runtime, "_set", setting)
    version = SharedCredentialVersion(
        revision=1,
        published_at=datetime(2026, 12, 24, tzinfo=UTC),
        credential_ref=uuid4(),
        envelope="encrypted",
    )
    asyncio.run(mark_shared_loaded(cast(object, Session()), version, pro_loaded=pro_loaded))  # type: ignore[arg-type]

    cleared = any(key == "external_services.runtime.deepseek.pro.loaded" for key, _ in writes)
    assert cleared is (pro_loaded is False)
    assert (
        "external_services.credentials.deepseek.loaded",
        {"revision": 1},
    ) in writes
