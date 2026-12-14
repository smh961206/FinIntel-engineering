from __future__ import annotations

from typing import Any, Protocol

from .models import (
    AuthStatus,
    CreatorProfile,
    LiveSnapshot,
    MediaDescriptor,
    Platform,
    PlatformRequest,
    PublicationDetail,
    PublicationPage,
)


class PlatformTransport(Protocol):
    async def request(self, request: PlatformRequest) -> dict[str, Any]: ...


class PlatformAdapter(Protocol):
    platform: Platform

    async def capabilities(self) -> dict[str, str]: ...

    async def check_auth(self) -> AuthStatus: ...

    async def resolve_creator(self, url: str) -> CreatorProfile: ...

    async def get_live_status(
        self,
        account_id: str,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> LiveSnapshot: ...

    async def resolve_live_media(
        self,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> MediaDescriptor: ...

    async def list_publications(
        self,
        account_id: str,
        cursor: str | None = None,
    ) -> PublicationPage: ...

    async def get_publication(self, publication_id: str) -> PublicationDetail: ...

    async def resolve_publication_media(
        self,
        publication: PublicationDetail,
    ) -> tuple[MediaDescriptor, ...]: ...
