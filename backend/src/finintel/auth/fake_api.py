"""Fake-only platform authorization status preview for the local UI."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict

from finintel.runtime.api import Dependency
from finintel.runtime.errors import IdempotencyConflict


class FakePlatform(StrEnum):
    BILIBILI = "bilibili"
    DOUYIN = "douyin"


class FakeCredentialState(StrEnum):
    VALID = "valid"
    EXPIRED = "expired"
    MISSING = "missing"
    UNREADABLE = "unreadable"
    REVOKED = "revoked"
    UNKNOWN = "unknown"


class FakeCredentialWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: FakeCredentialState


class FakeCredentialView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: FakePlatform
    state: FakeCredentialState
    checked_at: datetime | None
    display_name: str | None
    reusable: bool
    requires_scan: bool
    error_code: str | None


class FakeCredentialPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[FakeCredentialView]
    next_cursor: str | None


class FakeCredentialDirectory:
    """In-memory preview directory; it never reads or writes real credentials."""

    def __init__(self) -> None:
        now = datetime.now(UTC)
        self._lock = asyncio.Lock()
        self._idempotency: dict[
            tuple[FakePlatform, str],
            tuple[FakeCredentialState, FakeCredentialView],
        ] = {}
        self._entries: dict[FakePlatform, FakeCredentialView] = {
            FakePlatform.BILIBILI: self._build(
                FakePlatform.BILIBILI,
                FakeCredentialState.VALID,
                checked_at=now - timedelta(minutes=6),
            ),
            FakePlatform.DOUYIN: self._build(
                FakePlatform.DOUYIN,
                FakeCredentialState.EXPIRED,
                checked_at=now - timedelta(hours=2),
            ),
        }

    async def list(self) -> FakeCredentialPage:
        async with self._lock:
            return FakeCredentialPage(
                items=[entry.model_copy(deep=True) for entry in self._entries.values()],
                next_cursor=None,
            )

    async def update(
        self,
        platform: FakePlatform,
        state: FakeCredentialState,
        idempotency_key: str,
    ) -> FakeCredentialView:
        async with self._lock:
            existing = self._idempotency.get((platform, idempotency_key))
            if existing is not None:
                previous_state, previous_view = existing
                if previous_state is not state:
                    raise IdempotencyConflict(
                        "the idempotency key was already used for a different fake credential state"
                    )
                return previous_view.model_copy(deep=True)
            updated = self._build(platform, state, checked_at=datetime.now(UTC))
            self._entries[platform] = updated
            self._idempotency[(platform, idempotency_key)] = (state, updated.model_copy(deep=True))
            return updated.model_copy(deep=True)

    @classmethod
    def _build(
        cls,
        platform: FakePlatform,
        state: FakeCredentialState,
        *,
        checked_at: datetime,
    ) -> FakeCredentialView:
        return FakeCredentialView(
            platform=platform,
            state=state,
            checked_at=checked_at,
            display_name=cls._display_name(platform, state),
            reusable=state is FakeCredentialState.VALID,
            requires_scan=state
            in {
                FakeCredentialState.EXPIRED,
                FakeCredentialState.MISSING,
                FakeCredentialState.UNREADABLE,
            },
            error_code=cls._error_code(state),
        )

    @staticmethod
    def _display_name(
        platform: FakePlatform,
        state: FakeCredentialState,
    ) -> str | None:
        if state is FakeCredentialState.MISSING:
            return None
        return "Fake B站测试账号" if platform is FakePlatform.BILIBILI else "Fake 抖音测试账号"

    @staticmethod
    def _error_code(state: FakeCredentialState) -> str | None:
        return {
            FakeCredentialState.VALID: None,
            FakeCredentialState.EXPIRED: "AUTH_EXPIRED",
            FakeCredentialState.MISSING: "CREDENTIAL_MISSING",
            FakeCredentialState.UNREADABLE: "CREDENTIAL_UNREADABLE",
            FakeCredentialState.REVOKED: "CREDENTIAL_REVOKED",
            FakeCredentialState.UNKNOWN: "AUTH_CHECK_UNKNOWN",
        }[state]


def build_fake_platform_auth_router(
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["fake-test-harness"])
    directory = FakeCredentialDirectory()

    @router.get(
        "/fake/credentials",
        response_model=FakeCredentialPage,
        operation_id="listFakeCredentials",
        dependencies=[Depends(require_session)],
    )
    async def list_fake_credentials() -> FakeCredentialPage:
        return await directory.list()

    @router.post(
        "/fake/credentials/{platform}",
        response_model=FakeCredentialView,
        operation_id="updateFakeCredential",
        dependencies=[Depends(require_session), Depends(require_csrf)],
    )
    async def update_fake_credential(
        platform: FakePlatform,
        body: FakeCredentialWrite,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> FakeCredentialView:
        del x_csrf_token
        return await directory.update(platform, body.state, idempotency_key)

    return router


__all__ = [
    "FakeCredentialDirectory",
    "FakeCredentialPage",
    "FakeCredentialState",
    "FakeCredentialView",
    "FakeCredentialWrite",
    "FakePlatform",
    "build_fake_platform_auth_router",
]
