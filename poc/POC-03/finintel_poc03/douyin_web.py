from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import SecretStr, field_validator, model_validator

from .douyin_ab_sign import a_bogus_sign
from .live_recorder import read_validated_external_bytes, validate_external_url
from .models import ErrorCode, PlatformError, StrictModel

DOUYIN_WEB_ORIGIN = "https://live.douyin.com"
DOUYIN_WEB_ENTER_URL = f"{DOUYIN_WEB_ORIGIN}/webcast/room/web/enter/"
DOUYIN_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/116.0.5845.97 Safari/537.36 "
    "Core/1.116.567.400 QQBrowser/19.7.6764.400"
)
DOUYIN_WEB_TIMEOUT_S = 30
MAX_DOUYIN_RESPONSE_BYTES = 8 * 1024 * 1024

AbSigner = Callable[[str, str], str]
_AB_SIGNER: AbSigner = a_bogus_sign


class DouyinStreamCandidate(StrictModel):
    quality: str
    protocol: Literal["FLV", "HLS"]
    access_reference: SecretStr

    @field_validator("quality")
    @classmethod
    def quality_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("quality must not be blank")
        return value

    @field_validator("access_reference")
    @classmethod
    def reject_non_http_media_reference(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        parsed = urlsplit(raw)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Douyin media candidate must be an HTTP(S) URL")
        return value


class DouyinWebStreamData(StrictModel):
    web_rid: str
    provider_room_id: str | None = None
    status: int
    anchor_name: str
    anchor_sec_uid: str | None = None
    title: str | None = None
    flv_candidates: tuple[DouyinStreamCandidate, ...] = ()
    hls_candidates: tuple[DouyinStreamCandidate, ...] = ()
    observed_at: datetime

    @field_validator("web_rid")
    @classmethod
    def web_rid_must_be_numeric(cls, value: str) -> str:
        if not value.isdigit() or int(value) <= 0:
            raise ValueError("web_rid must be a positive decimal string")
        return value

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def live_room_must_have_a_media_candidate(self) -> DouyinWebStreamData:
        if self.status == 2 and not self.flv_candidates and not self.hls_candidates:
            raise ValueError("live Douyin room has no media candidate")
        return self


class DouyinUserLiveStatus(StrictModel):
    user_id: str
    status: int
    provider_room_id: str | None = None
    record_present: bool = True
    observed_at: datetime

    @field_validator("user_id")
    @classmethod
    def user_id_must_be_numeric(cls, value: str) -> str:
        if not value.isdigit() or int(value) <= 0:
            raise ValueError("user_id must be a positive decimal string")
        return value

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def live_status_requires_room(self) -> DouyinUserLiveStatus:
        if self.status not in {0, 1}:
            raise ValueError("status must be 0 (offline) or 1 (live)")
        if self.status == 1 and not self.provider_room_id:
            raise ValueError("live status requires provider_room_id")
        if not self.record_present and (self.status != 0 or self.provider_room_id is not None):
            raise ValueError("target-absent status must be offline without a provider room")
        return self


class DouyinUserLiveStatusShape(StrictModel):
    top_level_keys: tuple[str, ...]
    status_code: int | None = None
    data_shape: Literal["missing", "null", "array", "object", "scalar"]
    data_group_count: int
    valid_group_count: int
    invalid_group_count: int
    user_live_entry_count: int
    invalid_user_live_entry_count: int
    expected_user_entry_count: int
    expected_user_id_present: bool
    matched_live_status: int | None = None
    matched_room_id_present: bool = False
    classification: Literal["EXPECTED_USER_PRESENT", "TARGET_ABSENT", "STRUCTURE_INVALID"]


class DouyinReflowResponseShape(StrictModel):
    top_level_keys: tuple[str, ...]
    status_code: int | None = None
    data_shape: Literal["missing", "null", "array", "object", "scalar"]
    room_present: bool
    room_id_present: bool
    room_id_matches: bool
    room_status: int | None = None
    owner_present: bool
    owner_sec_uid_present: bool
    owner_sec_uid_matches: bool
    web_rid_present: bool
    classification: Literal["ROOM_PRESENT", "ROOM_ABSENT", "STRUCTURE_INVALID"]


class DouyinLiveRoomIdentity(StrictModel):
    web_rid: str
    provider_room_id: str
    status: int
    anchor_name: str | None = None
    anchor_sec_uid: str
    title: str | None = None
    observed_at: datetime

    @field_validator("web_rid")
    @classmethod
    def web_rid_must_be_numeric(cls, value: str) -> str:
        if not value.isdigit() or int(value) <= 0:
            raise ValueError("web_rid must be a positive decimal string")
        return value

    @field_validator("provider_room_id")
    @classmethod
    def provider_room_id_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("provider_room_id must not be blank")
        return value.strip()

    @field_validator("anchor_sec_uid")
    @classmethod
    def anchor_sec_uid_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("anchor_sec_uid must not be blank")
        return value.strip()

    @field_validator("observed_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        return value.astimezone(UTC)


def configure_douyin_ab_signer(signer: AbSigner | None) -> None:
    global _AB_SIGNER
    _AB_SIGNER = signer or a_bogus_sign


def normalize_douyin_live_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower().rstrip(".") != "live.douyin.com"
        or parsed.port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Douyin live URL must use https://live.douyin.com/<digits>",
            retryable=False,
        )
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 1 or not parts[0].isdigit() or int(parts[0]) <= 0:
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Douyin live URL must contain one positive numeric web_rid",
            retryable=False,
        )
    return parts[0]


def validate_douyin_stream_owner(
    data: DouyinWebStreamData,
    expected_sec_uid: str,
) -> None:
    if not data.anchor_sec_uid:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin live response did not expose anchor sec_uid",
            retryable=False,
        )
    if data.anchor_sec_uid != expected_sec_uid:
        raise PlatformError(
            ErrorCode.TARGET_MISMATCH,
            "Douyin live room does not belong to the monitored account",
            retryable=False,
        )


def select_douyin_media_candidate(
    data: DouyinWebStreamData,
    *,
    preferred_protocol: Literal["FLV", "HLS"] = "FLV",
) -> DouyinStreamCandidate | None:
    primary = data.flv_candidates if preferred_protocol == "FLV" else data.hls_candidates
    secondary = data.hls_candidates if preferred_protocol == "FLV" else data.flv_candidates
    for group in (primary, secondary):
        if group:
            return min(
                group,
                key=lambda item: (
                    item.quality != "ORIGIN",
                    item.quality,
                ),
            )
    return None


def _dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _decode_json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return None
    return _dict(decoded)


def _append_query_parameter(url: str, key: str, value: str) -> str:
    parsed = urlsplit(url)
    query = [
        (name, item)
        for name, item in parse_qsl(parsed.query, keep_blank_values=True)
        if name != key
    ]
    query.append((key, value))
    return urlunsplit(parsed._replace(query=urlencode(query)))


def _media_map(value: Any) -> dict[str, str]:
    if isinstance(value, str) and value:
        return {"ORIGIN": value}
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for raw_key, raw_url in value.items():
        if isinstance(raw_key, str) and isinstance(raw_url, str) and raw_url:
            result[raw_key] = raw_url
    return result


def _candidate_group(
    values: Mapping[str, str],
    protocol: Literal["FLV", "HLS"],
) -> tuple[DouyinStreamCandidate, ...]:
    candidates: list[DouyinStreamCandidate] = []
    for quality, url in values.items():
        try:
            candidates.append(
                DouyinStreamCandidate(
                    quality=quality,
                    protocol=protocol,
                    access_reference=SecretStr(url),
                )
            )
        except ValueError:
            continue
    return tuple(candidates)


def _origin_stream_maps(
    decoded_streams: list[dict[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    hls_candidates: dict[str, str] = {}
    flv_candidates: dict[str, str] = {}
    for decoded in decoded_streams:
        main = _dict(_dict(_dict(decoded.get("data")).get("origin")).get("main"))
        if not main:
            continue
        hls_url = main.get("hls")
        flv_url = main.get("flv")
        sdk_raw = main.get("sdk_params")
        sdk = _decode_json_object(sdk_raw) or {}
        codec = str(sdk.get("VCodec") or "").strip()
        if isinstance(hls_url, str) and hls_url:
            hls_candidates["ORIGIN"] = (
                _append_query_parameter(hls_url, "codec", codec) if codec else hls_url
            )
        if isinstance(flv_url, str) and flv_url:
            flv_candidates["ORIGIN"] = (
                _append_query_parameter(flv_url, "codec", codec) if codec else flv_url
            )
    return hls_candidates, flv_candidates


def _extract_stream_maps(room_data: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    stream_url = _dict(room_data.get("stream_url"))
    hls_map = _media_map(stream_url.get("hls_pull_url_map"))
    flv_map = _media_map(stream_url.get("flv_pull_url"))
    live_core_sdk_data = _dict(stream_url.get("live_core_sdk_data"))
    pull_datas = _dict(stream_url.get("pull_datas"))
    decoded_streams: list[dict[str, Any]] = []

    for pull_data in pull_datas.values():
        decoded = _decode_json_object(_dict(pull_data).get("stream_data"))
        if decoded is not None:
            decoded_streams.append(decoded)
    if not decoded_streams:
        core_pull_data = _dict(live_core_sdk_data.get("pull_data"))
        decoded = _decode_json_object(core_pull_data.get("stream_data"))
        if decoded is not None:
            decoded_streams.append(decoded)
    if not decoded_streams:
        if hls_map or flv_map:
            return hls_map, flv_map
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin stream_url did not contain a decodable stream_data object",
            retryable=False,
        )

    origin_hls, origin_flv = _origin_stream_maps(decoded_streams)
    return {**origin_hls, **hls_map}, {**origin_flv, **flv_map}


def _http_error_code(status: int) -> ErrorCode:
    if status == 401:
        return ErrorCode.AUTH_EXPIRED
    if status == 403:
        return ErrorCode.PERMISSION_DENIED
    if status == 404:
        return ErrorCode.ROOM_NOT_FOUND
    if status == 429:
        return ErrorCode.RATE_LIMITED
    if status >= 500:
        return ErrorCode.PLATFORM_UNAVAILABLE
    return ErrorCode.PLATFORM_UNAVAILABLE


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _fetch_text_sync(
    api_url: str,
    headers: Mapping[str, str],
    proxy_addr: str | None,
) -> str:
    if proxy_addr is None:
        try:
            status, _response_headers, body = read_validated_external_bytes(
                api_url,
                headers=headers,
                max_bytes=MAX_DOUYIN_RESPONSE_BYTES,
            )
        except (OSError, ValueError) as exc:
            raise PlatformError(
                ErrorCode.NETWORK_ERROR,
                "Douyin web/enter request failed before a valid response",
                retryable=True,
            ) from exc
        if not 200 <= status < 300:
            raise PlatformError(
                _http_error_code(status),
                f"Douyin web/enter request failed with HTTP {status}",
                retryable=status in {408, 429, 500, 502, 503, 504},
            )
        if len(body) > MAX_DOUYIN_RESPONSE_BYTES:
            raise PlatformError(
                ErrorCode.PLATFORM_UNAVAILABLE,
                "Douyin web/enter response exceeded the safety limit",
                retryable=False,
            )
        return body.decode("utf-8", errors="strict")

    validate_external_url(api_url)
    proxies = {"http": proxy_addr, "https": proxy_addr}
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(proxies),
        _RejectRedirects(),
    )
    request = urllib.request.Request(api_url, headers=dict(headers), method="GET")
    try:
        with opener.open(request, timeout=DOUYIN_WEB_TIMEOUT_S) as response:
            body = response.read(MAX_DOUYIN_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise PlatformError(
            _http_error_code(exc.code),
            f"Douyin web/enter request failed with HTTP {exc.code}",
            retryable=exc.code in {408, 429, 500, 502, 503, 504},
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PlatformError(
            ErrorCode.NETWORK_ERROR,
            "Douyin web/enter request failed before a valid response",
            retryable=True,
        ) from exc
    if len(body) > MAX_DOUYIN_RESPONSE_BYTES:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Douyin web/enter response exceeded the safety limit",
            retryable=False,
        )
    return cast(bytes, body).decode("utf-8", errors="strict")


async def _async_request_text(
    api_url: str,
    headers: Mapping[str, str],
    proxy_addr: str | None,
) -> str:
    return await asyncio.to_thread(_fetch_text_sync, api_url, headers, proxy_addr)


def parse_douyin_web_enter_payload(
    payload: Mapping[str, Any],
    *,
    web_rid: str,
) -> DouyinWebStreamData:
    data = _dict(payload.get("data"))
    rooms = _list(data.get("data"))
    user = _dict(data.get("user"))
    if not rooms or not isinstance(rooms[0], dict):
        raise PlatformError(
            ErrorCode.UNSUPPORTED_LIVE_FORMAT,
            "Douyin web/enter did not return a web-playable live room",
            retryable=False,
        )
    room_data = cast(dict[str, Any], rooms[0])
    raw_status = room_data.get("status")
    if isinstance(raw_status, bool) or not isinstance(raw_status, int):
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin room status is missing or invalid",
            retryable=False,
        )
    status = raw_status
    flv_candidates: tuple[DouyinStreamCandidate, ...] = ()
    hls_candidates: tuple[DouyinStreamCandidate, ...] = ()
    if status == 2:
        stream_url = _dict(room_data.get("stream_url"))
        if not stream_url:
            raise PlatformError(
                ErrorCode.UNSUPPORTED_LIVE_FORMAT,
                "Douyin live type is not supported by the web player",
                retryable=False,
            )
        hls_map, flv_map = _extract_stream_maps(room_data)
        flv_candidates = _candidate_group(flv_map, "FLV")
        hls_candidates = _candidate_group(hls_map, "HLS")
        if not flv_candidates and not hls_candidates:
            raise PlatformError(
                ErrorCode.UNSUPPORTED_LIVE_FORMAT,
                "Douyin live response contained no playable FLV/HLS candidate",
                retryable=False,
            )

    owner = _dict(room_data.get("owner"))
    anchor_sec_uid = user.get("sec_uid") or owner.get("sec_uid")
    provider_room_id = room_data.get("id_str") or room_data.get("id")
    title = room_data.get("title")
    return DouyinWebStreamData(
        web_rid=web_rid,
        provider_room_id=str(provider_room_id) if provider_room_id else None,
        status=status,
        anchor_name=str(user.get("nickname") or ""),
        anchor_sec_uid=str(anchor_sec_uid) if anchor_sec_uid else None,
        title=str(title) if title else None,
        flv_candidates=flv_candidates,
        hls_candidates=hls_candidates,
        observed_at=datetime.now(UTC),
    )


def _required_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            f"Douyin {field_name} is missing or invalid",
            retryable=False,
        )
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise PlatformError(
        ErrorCode.SCHEMA_CHANGED,
        f"Douyin {field_name} is missing or invalid",
        retryable=False,
    )


def _positive_decimal(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    candidate = str(value or "").strip()
    if candidate.isdigit() and int(candidate) > 0:
        return candidate
    return None


def _non_negative_int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _response_field_shape(
    payload: Mapping[str, Any],
    field: str,
) -> Literal["missing", "null", "array", "object", "scalar"]:
    if field not in payload:
        return "missing"
    value = payload[field]
    if value is None:
        return "null"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "scalar"


def _top_level_keys(payload: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(sorted(payload.keys()))


def summarize_douyin_user_live_status_payload(
    payload: Mapping[str, Any],
    *,
    expected_user_id: str,
) -> DouyinUserLiveStatusShape:
    groups = _list(payload.get("data"))
    valid_groups: list[dict[str, Any]] = []
    invalid_group_count = 0
    for group in groups:
        group_data = _dict(group)
        if not group_data or not isinstance(group_data.get("user_live"), list):
            invalid_group_count += 1
            continue
        valid_groups.append(group_data)

    user_live_entries: list[dict[str, Any]] = []
    invalid_user_live_entry_count = 0
    for group in valid_groups:
        for live in _list(group.get("user_live")):
            live_data = _dict(live)
            if not live_data:
                invalid_user_live_entry_count += 1
                continue
            user_live_entries.append(live_data)

    expected = _positive_decimal(expected_user_id)
    expected_entries = [
        live
        for live in user_live_entries
        if _positive_decimal(live.get("user_id_str") or live.get("user_id")) == expected
    ]
    expected_user_id_present = expected is not None and bool(expected_entries)
    matched_live_status = (
        _non_negative_int_or_none(expected_entries[0].get("live_status"))
        if expected_entries
        else None
    )
    matched_room_id_present = bool(
        expected_entries
        and _positive_decimal(
            expected_entries[0].get("room_id_str") or expected_entries[0].get("room_id")
        )
    )

    status_code = _non_negative_int_or_none(payload.get("status_code"))
    data_shape = _response_field_shape(payload, "data")
    structure_valid = (
        status_code is not None
        and data_shape == "array"
        and (not groups or bool(valid_groups))
        and invalid_group_count == 0
        and invalid_user_live_entry_count == 0
    )
    if not structure_valid:
        classification: Literal[
            "EXPECTED_USER_PRESENT",
            "TARGET_ABSENT",
            "STRUCTURE_INVALID",
        ] = "STRUCTURE_INVALID"
    elif expected_user_id_present:
        classification = "EXPECTED_USER_PRESENT"
    else:
        classification = "TARGET_ABSENT"

    return DouyinUserLiveStatusShape(
        top_level_keys=_top_level_keys(payload),
        status_code=status_code,
        data_shape=data_shape,
        data_group_count=len(groups),
        valid_group_count=len(valid_groups),
        invalid_group_count=invalid_group_count,
        user_live_entry_count=len(user_live_entries),
        invalid_user_live_entry_count=invalid_user_live_entry_count,
        expected_user_entry_count=len(expected_entries),
        expected_user_id_present=expected_user_id_present,
        matched_live_status=matched_live_status,
        matched_room_id_present=matched_room_id_present,
        classification=classification,
    )


def summarize_douyin_reflow_payload(
    payload: Mapping[str, Any],
    *,
    expected_provider_room_id: str,
    expected_sec_uid: str,
) -> DouyinReflowResponseShape:
    status_code = _non_negative_int_or_none(payload.get("status_code"))
    data_shape = _response_field_shape(payload, "data")
    data = _dict(payload.get("data"))
    room = _dict(data.get("room"))
    owner = _dict(room.get("owner"))
    room_id = room.get("id_str") or room.get("id")
    owner_sec_uid = str(owner.get("sec_uid") or "").strip()
    structure_valid = status_code is not None and data_shape == "object" and bool(room)
    classification: Literal["ROOM_PRESENT", "ROOM_ABSENT", "STRUCTURE_INVALID"] = (
        "ROOM_PRESENT"
        if structure_valid
        else "STRUCTURE_INVALID"
        if data_shape != "object" or status_code is None
        else "ROOM_ABSENT"
    )
    return DouyinReflowResponseShape(
        top_level_keys=_top_level_keys(payload),
        status_code=status_code,
        data_shape=data_shape,
        room_present=bool(room),
        room_id_present=_positive_decimal(room_id) is not None,
        room_id_matches=_positive_decimal(room_id) == _positive_decimal(expected_provider_room_id),
        room_status=_non_negative_int_or_none(room.get("status")),
        owner_present=bool(owner),
        owner_sec_uid_present=bool(owner_sec_uid),
        owner_sec_uid_matches=bool(owner_sec_uid) and owner_sec_uid == expected_sec_uid,
        web_rid_present=_positive_decimal(owner.get("web_rid")) is not None,
        classification=classification,
    )


def parse_douyin_user_live_status_payload(
    payload: Mapping[str, Any],
    *,
    expected_user_id: str,
    observed_at: datetime | None = None,
) -> DouyinUserLiveStatus:
    expected = _positive_decimal(expected_user_id)
    if expected is None:
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "expected Douyin user_id must be a positive decimal string",
            retryable=False,
        )
    shape = summarize_douyin_user_live_status_payload(
        payload,
        expected_user_id=expected,
    )
    shape_details = {"response_shape": shape.model_dump(mode="json")}
    status_code = shape.status_code
    if status_code is None:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin status_code is missing or invalid",
            retryable=False,
            details=shape_details,
        )
    if status_code != 0:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            f"Douyin user live status returned code {status_code}",
            retryable=False,
            details=shape_details,
        )
    if shape.data_shape != "array":
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin user live status data is not an array",
            retryable=False,
            details=shape_details,
        )
    if shape.data_group_count == 0:
        raise PlatformError(
            ErrorCode.TARGET_ABSENT,
            "Douyin live status returned no data groups",
            retryable=False,
            details=shape_details,
        )
    if shape.invalid_group_count or shape.invalid_user_live_entry_count:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin user live status contains malformed groups or entries",
            retryable=False,
            details=shape_details,
        )
    for group in _list(payload.get("data")):
        group_data = _dict(group)
        for live in _list(group_data.get("user_live")):
            live_data = _dict(live)
            user_id = _positive_decimal(live_data.get("user_id_str") or live_data.get("user_id"))
            if user_id != expected:
                continue
            if shape.matched_live_status is None:
                raise PlatformError(
                    ErrorCode.SCHEMA_CHANGED,
                    "Douyin live status field is missing or invalid",
                    retryable=False,
                    details=shape_details,
                )
            live_status = shape.matched_live_status
            provider_room_id = _positive_decimal(
                live_data.get("room_id_str") or live_data.get("room_id")
            )
            if live_status == 1 and provider_room_id is None:
                raise PlatformError(
                    ErrorCode.SCHEMA_CHANGED,
                    "Douyin live status omitted a valid room_id",
                    retryable=False,
                    details=shape_details,
                )
            return DouyinUserLiveStatus(
                user_id=user_id,
                status=live_status,
                provider_room_id=provider_room_id,
                observed_at=observed_at or datetime.now(UTC),
            )
    return DouyinUserLiveStatus(
        user_id=expected,
        status=0,
        provider_room_id=None,
        record_present=False,
        observed_at=observed_at or datetime.now(UTC),
    )


def parse_douyin_reflow_payload(
    payload: Mapping[str, Any],
    *,
    expected_provider_room_id: str,
    expected_sec_uid: str,
    observed_at: datetime | None = None,
) -> DouyinLiveRoomIdentity:
    shape = summarize_douyin_reflow_payload(
        payload,
        expected_provider_room_id=expected_provider_room_id,
        expected_sec_uid=expected_sec_uid,
    )
    shape_details = {"response_shape": shape.model_dump(mode="json")}
    status_code = shape.status_code
    if status_code is None:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin room reflow status_code is missing or invalid",
            retryable=False,
            details=shape_details,
        )
    if status_code != 0:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            f"Douyin room reflow returned code {status_code}",
            retryable=False,
            details=shape_details,
        )
    room = _dict(_dict(payload.get("data")).get("room"))
    provider_room_id = _positive_decimal(room.get("id_str") or room.get("id"))
    expected_room_id = _positive_decimal(expected_provider_room_id)
    if provider_room_id is None or expected_room_id is None:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin room reflow omitted a valid provider room_id",
            retryable=False,
            details=shape_details,
        )
    if provider_room_id != expected_room_id:
        raise PlatformError(
            ErrorCode.TARGET_MISMATCH,
            "Douyin room reflow returned a different provider room",
            retryable=False,
            details=shape_details,
        )
    owner = _dict(room.get("owner"))
    web_rid = _positive_decimal(owner.get("web_rid"))
    if web_rid is None:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin room reflow omitted a valid web_rid",
            retryable=False,
            details=shape_details,
        )
    anchor_sec_uid = str(owner.get("sec_uid") or "").strip()
    if anchor_sec_uid != expected_sec_uid:
        raise PlatformError(
            ErrorCode.TARGET_MISMATCH,
            "Douyin room reflow returned a different creator",
            retryable=False,
            details=shape_details,
        )
    if shape.room_status is None:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin room reflow omitted a valid room status",
            retryable=False,
            details=shape_details,
        )
    status = shape.room_status
    return DouyinLiveRoomIdentity(
        web_rid=web_rid,
        provider_room_id=provider_room_id,
        status=status,
        anchor_name=str(owner.get("nickname") or "").strip() or None,
        anchor_sec_uid=anchor_sec_uid,
        title=str(room.get("title") or "").strip() or None,
        observed_at=observed_at or datetime.now(UTC),
    )


async def get_douyin_web_stream_data(
    url: str,
    proxy_addr: str | None = None,
    cookies: str | None = None,
    ms_token: str | None = None,
) -> DouyinWebStreamData:
    """Legacy direct-HTTP compatibility probe; not used by the current live adapter."""
    web_rid = normalize_douyin_live_url(url)
    if not cookies or not cookies.strip():
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Douyin web/enter requires an authorized Cookie header",
            retryable=False,
        )
    if "\r" in cookies or "\n" in cookies:
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Douyin Cookie header contains invalid control characters",
            retryable=False,
        )
    headers = {
        "referer": f"{DOUYIN_WEB_ORIGIN}/{web_rid}",
        "user-agent": DOUYIN_USER_AGENT,
        "accept": "application/json, text/plain, */*",
        "accept-language": "zh-CN,zh;q=0.9",
        "cookie": cookies,
    }

    signer = _AB_SIGNER
    session_ms_token = ms_token or _cookie_value(cookies, "msToken")
    session_ms_token = session_ms_token or os.environ.get("POC03_DOUYIN_MS_TOKEN", "")

    params = {
        "aid": "6383",
        "app_name": "douyin_web",
        "live_id": "1",
        "device_platform": "web",
        "language": "zh-CN",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_name": "Chrome",
        "browser_version": "116.0.0.0",
        "web_rid": web_rid,
        "msToken": session_ms_token,
    }
    query = urlencode(params)
    signature = signer(query, DOUYIN_USER_AGENT)
    if not signature or "\r" in signature or "\n" in signature:
        raise PlatformError(
            ErrorCode.UNSUPPORTED_FEATURE,
            "Douyin a_bogus signer returned an invalid signature",
            retryable=False,
        )
    api = f"{DOUYIN_WEB_ENTER_URL}?{query}&{urlencode({'a_bogus': signature})}"
    response_text = await _async_request_text(api, headers, proxy_addr)
    try:
        payload = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Douyin web/enter returned non-JSON data",
            retryable=False,
        ) from exc
    return parse_douyin_web_enter_payload(_dict(payload), web_rid=web_rid)


def _cookie_value(cookie_header: str, name: str) -> str | None:
    for raw in cookie_header.split(";"):
        key, separator, value = raw.strip().partition("=")
        if separator and key == name and value:
            return value
    return None
