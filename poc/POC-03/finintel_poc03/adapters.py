from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from .links import parse_platform_link
from .models import (
    AuthState,
    AuthStatus,
    CapabilityState,
    CreatorProfile,
    ErrorCode,
    LiveSnapshot,
    MediaDescriptor,
    Platform,
    PlatformError,
    PlatformRequest,
    PublicationDetail,
    PublicationPage,
    PublicationSummary,
)
from .protocol import PlatformAdapter, PlatformTransport


class BasePlatformAdapter(PlatformAdapter):
    platform: Platform

    def __init__(self, transport: PlatformTransport) -> None:
        self.transport = transport

    async def request(self, operation: str, **parameters: Any) -> dict[str, Any]:
        return await self.transport.request(
            PlatformRequest(
                platform=self.platform,
                operation=operation,
                parameters=parameters,
            )
        )

    async def capabilities(self) -> dict[str, str]:
        return {
            "auth_qr": CapabilityState.UNVERIFIED.value,
            "creator_identity": CapabilityState.UNVERIFIED.value,
            "live_status": CapabilityState.UNVERIFIED.value,
            "live_media": CapabilityState.UNVERIFIED.value,
            "publication_list": CapabilityState.UNVERIFIED.value,
            "publication_detail": CapabilityState.UNVERIFIED.value,
            "publication_media": CapabilityState.UNVERIFIED.value,
            "article": CapabilityState.UNVERIFIED.value,
            "image_text": CapabilityState.UNVERIFIED.value,
            "text_post": CapabilityState.UNVERIFIED.value,
            "link_import": CapabilityState.UNVERIFIED.value,
        }

    async def check_auth(self) -> AuthStatus:
        payload = await self.request("AUTH_CHECK")
        try:
            return AuthStatus(
                platform=self.platform,
                state=AuthState(payload["state"]),
                checked_at=payload["observed_at"],
                identity_label=payload.get("identity_label"),
                credential_version=payload.get("credential_version"),
                requires_rescan=payload["state"] == AuthState.EXPIRED.value,
            )
        except (KeyError, ValidationError, ValueError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "authorization response schema changed",
                retryable=False,
            ) from exc

    async def resolve_creator(self, url: str) -> CreatorProfile:
        parsed = parse_platform_link(self.platform, url)
        payload = await self.request(
            "RESOLVE_CREATOR",
            url=parsed.normalized_url,
            platform_id=parsed.platform_id,
        )
        try:
            return CreatorProfile(
                platform=self.platform,
                platform_creator_id=payload["platform_creator_id"],
                display_name=payload["display_name"],
                canonical_url=payload["canonical_url"],
                observed_at=payload["observed_at"],
                room_id=payload.get("room_id"),
                web_rid=payload.get("web_rid"),
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "creator response schema changed",
                retryable=False,
            ) from exc

    async def get_live_status(
        self,
        account_id: str,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> LiveSnapshot:
        payload = await self.request(
            "GET_LIVE_STATUS",
            account_id=account_id,
            room_id=room_id,
            web_rid=web_rid,
        )
        try:
            return LiveSnapshot(
                platform=self.platform,
                account_id=account_id,
                room_id=room_id,
                web_rid=web_rid,
                state=payload["state"],
                observed_at=payload["observed_at"],
                started_at=payload.get("started_at"),
                provider_session_id=payload.get("provider_session_id"),
                title=payload.get("title"),
                evidence_kind=payload["evidence_kind"],
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "live response schema changed",
                retryable=False,
            ) from exc

    async def resolve_live_media(
        self,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> MediaDescriptor:
        payload = await self.request(
            "RESOLVE_LIVE_MEDIA",
            room_id=room_id,
            web_rid=web_rid,
        )
        try:
            return MediaDescriptor(
                platform=self.platform,
                media_id=payload["media_id"],
                kind=payload["kind"],
                protocol_hint=payload.get("protocol_hint"),
                codec_hint=payload.get("codec_hint"),
                expires_at=payload.get("expires_at"),
                access_reference=payload["access_reference"],
                authorized_scope=payload["authorized_scope"],
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "live media response schema changed",
                retryable=False,
            ) from exc

    async def list_publications(
        self,
        account_id: str,
        cursor: str | None = None,
    ) -> PublicationPage:
        payload = await self.request(
            "LIST_PUBLICATIONS",
            account_id=account_id,
            cursor=cursor,
        )
        try:
            return PublicationPage(
                platform=self.platform,
                items=tuple(
                    PublicationSummary(
                        **item,
                        platform=self.platform,
                    )
                    for item in payload["items"]
                ),
                next_cursor=payload.get("next_cursor"),
                has_more=payload.get("has_more", False),
                observed_at=payload["observed_at"],
                schema_version=payload["schema_version"],
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "publication page schema changed",
                retryable=False,
            ) from exc

    async def get_publication(self, publication_id: str) -> PublicationDetail:
        payload = await self.request(
            "GET_PUBLICATION",
            publication_id=publication_id,
        )
        try:
            summary = PublicationSummary(**payload["summary"], platform=self.platform)
            return PublicationDetail(
                summary=summary,
                body_text=payload.get("body_text"),
                image_ids=tuple(payload.get("image_ids", ())),
                video_parts=tuple(payload.get("video_parts", ())),
                repost_of=payload.get("repost_of"),
                source_metadata=payload.get("source_metadata", {}),
                observed_at=payload["observed_at"],
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "publication detail schema changed",
                retryable=False,
            ) from exc

    async def resolve_publication_media(
        self,
        publication: PublicationDetail,
    ) -> tuple[MediaDescriptor, ...]:
        payload = await self.request(
            "RESOLVE_PUBLICATION_MEDIA",
            publication_id=publication.summary.publication_id,
        )
        try:
            return tuple(
                MediaDescriptor(
                    platform=self.platform,
                    media_id=item["media_id"],
                    kind=item["kind"],
                    protocol_hint=item.get("protocol_hint"),
                    codec_hint=item.get("codec_hint"),
                    expires_at=item.get("expires_at"),
                    access_reference=item["access_reference"],
                    authorized_scope=item["authorized_scope"],
                )
                for item in payload["items"]
            )
        except (KeyError, ValidationError) as exc:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "publication media schema changed",
                retryable=False,
            ) from exc


class BilibiliAdapter(BasePlatformAdapter):
    platform = Platform.BILIBILI


class DouyinAdapter(BasePlatformAdapter):
    platform = Platform.DOUYIN


def adapter_for(platform: Platform, transport: PlatformTransport) -> PlatformAdapter:
    if platform == Platform.BILIBILI:
        return BilibiliAdapter(transport)
    return DouyinAdapter(transport)
