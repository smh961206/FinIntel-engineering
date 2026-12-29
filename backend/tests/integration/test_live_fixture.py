"""离线核对共享临时库的夹具隔离，不作为 PG17 集成验收。"""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from live_fixture import (
    idle_archive_dsn,
    seed_system_budget,
    temporary_summary_prompt,
    temporary_summary_route,
)

from finintel.ai.prompts import PromptVersionService
from finintel.ai.scene_routing import default_route
from finintel.ai.service_policy import POLICY_KEY, PolicyVersion
from finintel.db.models import Setting


def test_archive_uses_same_local_port_and_runtime_role(monkeypatch: pytest.MonkeyPatch) -> None:
    base = "postgresql+psycopg://finintel_app@127.0.0.1:54567/"
    monkeypatch.setenv("M004_APP_ASYNC_DSN", base + "finintel")
    monkeypatch.setenv("PGPORT", "54567")
    monkeypatch.delenv("M004_ARCHIVE_IDLE", raising=False)
    assert idle_archive_dsn() == base + "finintel"
    monkeypatch.setenv("M004_ARCHIVE_IDLE", "1")
    assert idle_archive_dsn() == base + "m004_archive_idle"


@pytest.mark.parametrize(
    ("port", "target"),
    [
        ("54567", "finintel_app@192.0.2.1:54567/finintel"),
        ("54567", "finintel_owner@127.0.0.1:54567/finintel"),
        ("54567", "finintel_app@127.0.0.1:54567/finintel?hostaddr=192.0.2.1"),
        ("54567", "finintel_app@127.0.0.1:54568/finintel"),
        ("5432", "finintel_app@127.0.0.1:5432/finintel"),
        ("", "finintel_app@127.0.0.1:/finintel"),
    ],
)
def test_archive_rejects_other_targets(
    monkeypatch: pytest.MonkeyPatch, port: str, target: str
) -> None:
    monkeypatch.setenv("PGPORT", port)
    monkeypatch.setenv("M004_APP_ASYNC_DSN", "postgresql+psycopg://" + target)
    with pytest.raises(ValueError, match="本机临时 PG"):
        idle_archive_dsn()


@pytest.mark.parametrize("seeded", [False, True])
def test_temporary_summary_route_restores_budget_after_error(seeded: bool) -> None:
    async def scenario() -> None:
        row: Setting | None = None

        def insert(setting: Setting) -> None:
            nonlocal row
            assert row is None
            assert setting.key == POLICY_KEY
            row = setting

        def remove(setting: Setting) -> None:
            nonlocal row
            assert row is setting
            row = None

        database = MagicMock()
        session = database.session_factory.begin.return_value.__aenter__.return_value
        session.scalar = AsyncMock(side_effect=lambda _: row)
        session.add = Mock(side_effect=insert)
        session.delete = AsyncMock(side_effect=remove)
        if seeded:
            await seed_system_budget(database)
        original = row
        saved = deepcopy(row.value) if row is not None else None
        route = default_route("PT-010").model_dump()

        async def change_route() -> None:
            async with temporary_summary_route(database, 71, route):
                assert row is not None
                version = PolicyVersion.model_validate(row.value)
                assert version.revision == 71
                assert version.policy.routes["PT-010"] == default_route("PT-010")
                if seeded:
                    assert version.policy.daily_limit == 5
                    assert version.policy.monthly_limit == 20
                row.value = {**row.value, "revision": 72}
                raise RuntimeError("模拟重启")

        with pytest.raises(RuntimeError, match="模拟重启"):
            await change_route()
        assert row is original
        assert (row.value if row is not None else None) == saved

    asyncio.run(scenario())


def test_temporary_summary_prompt_restores_previous_revision() -> None:
    async def scenario() -> None:
        prompts = Mock(spec=PromptVersionService)
        prompts.published_snapshot.return_value.task.revision = 22
        async with temporary_summary_prompt(prompts, "旧版分章样本"):
            prompts.publish.assert_awaited_once_with(prompts.save_draft.return_value.id)
            prompts.rollback.assert_not_awaited()
        prompts.rollback.assert_awaited_once()
        assert prompts.rollback.await_args.kwargs["code"] == "PT-010"
        assert prompts.rollback.await_args.kwargs["target_revision"] == 22

    asyncio.run(scenario())
