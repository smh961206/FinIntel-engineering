from __future__ import annotations

import asyncio
import copy
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from .models import AuthState, ErrorCode, Platform, PlatformError, PlatformRequest


def _iso(offset_s: int = 0) -> str:
    return (datetime(2026, 12, 13, 10, 0, tzinfo=UTC) + timedelta(seconds=offset_s)).isoformat()


def _publication(
    publication_id: str,
    kind: str,
    title: str,
    *,
    pinned: bool = False,
) -> dict[str, Any]:
    return {
        "publication_id": publication_id,
        "kind": kind,
        "title": title,
        "published_at": _iso(-600 if pinned else 60),
        "canonical_url": f"https://fixture.invalid/publication/{publication_id}",
        "pinned": pinned,
        "is_new_after_baseline": not pinned,
    }


def fixture_catalog(platform: Platform) -> dict[str, Any]:
    if platform == Platform.BILIBILI:
        creator_id = "bili-mid-10001"
        room_id = "bili-room-20001"
        publication_id = "BV1POC03FIXTURE"
    else:
        creator_id = "douyin-sec-uid-10001"
        room_id = "douyin-room-20001"
        publication_id = "douyin-aweme-30001"
    return {
        "AUTH_CHECK": {
            "state": AuthState.VALID.value,
            "observed_at": _iso(),
            "identity_label": f"{platform.value}-fixture",
            "credential_version": 1,
        },
        "RESOLVE_CREATOR": {
            "platform_creator_id": creator_id,
            "display_name": f"{platform.value} 合成博主",
            "canonical_url": f"https://fixture.invalid/creator/{creator_id}",
            "observed_at": _iso(),
            "room_id": room_id,
        },
        "GET_LIVE_STATUS": {
            "state": "LIVE",
            "observed_at": _iso(),
            "started_at": _iso(-1200),
            "provider_session_id": f"{platform.value}-session-fixture",
            "title": "合成直播能力验证",
            "evidence_kind": "FAKE_PROVIDER_STATE",
        },
        "RESOLVE_LIVE_MEDIA": {
            "media_id": f"{platform.value}-live-media",
            "kind": "LIVE_VIDEO",
            "protocol_hint": "HLS",
            "codec_hint": "H264_AAC",
            "expires_at": _iso(300),
            "access_reference": f"secret-ref://poc03/{platform.value}/live-media",
            "authorized_scope": "synthetic-test-only",
        },
        "LIST_PUBLICATIONS": {
            "items": [
                _publication("pinned-old", "TEXT_POST", "置顶旧内容", pinned=True),
                _publication("new-001", "VIDEO", "新增视频"),
            ],
            "next_cursor": "cursor-page-2",
            "has_more": True,
            "observed_at": _iso(),
            "schema_version": "fixture-v1",
        },
        "GET_PUBLICATION": {
            "summary": _publication(publication_id, "VIDEO", "合成作品"),
            "body_text": "合成正文，不含真实平台内容。",
            "image_ids": ["img-1", "img-2"],
            "video_parts": [
                {"part_id": "p1", "page_no": 1, "title": "P1", "duration_ms": 65_000},
                {"part_id": "p2", "page_no": 2, "title": "P2", "duration_ms": 32_000},
            ],
            "subtitles": [
                {"subtitle_id": "sub-zh", "language": "zh-CN", "format": "json", "available": True}
            ],
            "repost_of": None,
            "source_metadata": {"fixture": True, "platform_version": "UNKNOWN"},
            "observed_at": _iso(),
        },
        "RESOLVE_PUBLICATION_MEDIA": {
            "items": [
                {
                    "media_id": f"{publication_id}-media-1",
                    "kind": "VIDEO",
                    "protocol_hint": "HTTPS",
                    "codec_hint": "H264_AAC",
                    "expires_at": _iso(300),
                    "access_reference": f"secret-ref://poc03/{platform.value}/publication-media",
                    "authorized_scope": "synthetic-test-only",
                }
            ]
        },
    }


@dataclass
class FakePlatformTransport:
    platform: Platform
    catalog: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, list[PlatformError]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    injected_latency_ms: float = 0.0

    def __post_init__(self) -> None:
        if not self.catalog:
            self.catalog = fixture_catalog(self.platform)

    async def request(self, request: PlatformRequest) -> dict[str, Any]:
        if request.platform != self.platform:
            raise PlatformError(
                ErrorCode.SCHEMA_CHANGED,
                "transport platform mismatch",
                retryable=False,
            )
        started = time.perf_counter()
        self.calls.append(
            {
                "operation": request.operation,
                "parameters": copy.deepcopy(request.parameters),
            }
        )
        if self.injected_latency_ms:
            await asyncio.sleep(self.injected_latency_ms / 1000)
        queued_errors = self.errors.get(request.operation, [])
        if queued_errors:
            raise queued_errors.pop(0)
        if request.operation not in self.catalog:
            raise PlatformError(
                ErrorCode.UNSUPPORTED_FEATURE,
                f"fixture operation not implemented: {request.operation}",
                retryable=False,
            )
        result = copy.deepcopy(self.catalog[request.operation])
        result["_fixture_elapsed_ms"] = (time.perf_counter() - started) * 1000
        return cast(dict[str, Any], result)
