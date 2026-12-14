from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from finintel_poc03 import douyin_web
from finintel_poc03.models import ErrorCode, PlatformError


@pytest.fixture(autouse=True)
def reset_ab_signer() -> Any:
    douyin_web.configure_douyin_ab_signer(None)
    yield
    douyin_web.configure_douyin_ab_signer(None)


def _stream_payload(*, hls: str, flv: str, codec: str | None = "avc1") -> dict[str, Any]:
    sdk_params = json.dumps({"VCodec": codec}) if codec is not None else "{}"
    return {
        "data": {
            "origin": {
                "main": {
                    "hls": hls,
                    "flv": flv,
                    "sdk_params": sdk_params,
                }
            }
        }
    }


def _live_response(
    *,
    status: int = 2,
    include_stream: bool = True,
    stream_payload: dict[str, Any] | None = None,
    sec_uid: str = "sec-fixture",
) -> dict[str, Any]:
    stream_url: dict[str, Any] = {}
    if include_stream:
        stream_data = json.dumps(
            stream_payload
            or _stream_payload(
                hls="https://media.example/live.m3u8?token=fixture",
                flv="https://media.example/live.flv?token=fixture",
            )
        )
        stream_url = {
            "live_core_sdk_data": {},
            "pull_datas": {"FULL_HD1": {"stream_data": stream_data}},
            "hls_pull_url_map": {
                "HD1": "https://media.example/hd1.m3u8?token=fixture",
            },
            "flv_pull_url": {
                "HD1": "https://media.example/hd1.flv?token=fixture",
            },
        }
    return {
        "data": {
            "user": {"nickname": "fixture anchor", "sec_uid": sec_uid},
            "data": [
                {
                    "id_str": "provider-room-fixture",
                    "status": status,
                    "title": "fixture live",
                    "stream_url": stream_url,
                }
            ],
        }
    }


def _install_response(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    calls: list[tuple[str, dict[str, str], str | None]],
) -> None:
    async def fake_request(
        api_url: str,
        headers: dict[str, str] | None,
        proxy_addr: str | None,
    ) -> str:
        calls.append((api_url, dict(headers or {}), proxy_addr))
        return json.dumps(payload)

    monkeypatch.setattr(douyin_web, "_async_request_text", fake_request)


def test_get_douyin_web_stream_data_builds_request_and_parses_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    _install_response(monkeypatch, _live_response(), calls)
    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")
    monkeypatch.setenv("POC03_DOUYIN_MS_TOKEN", "token-fixture")

    data = asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            "http://127.0.0.1:8080",
            "ttwid=fixture",
        )
    )

    assert data.web_rid == "352031498645"
    assert data.provider_room_id == "provider-room-fixture"
    assert data.anchor_sec_uid == "sec-fixture"
    assert data.status == 2
    assert len(data.flv_candidates) == 2
    assert len(data.hls_candidates) == 2
    origin = douyin_web.select_douyin_media_candidate(data)
    assert origin is not None
    assert origin.quality in {"ORIGIN", "HD1"}
    assert "token=fixture" in origin.access_reference.get_secret_value()

    api_url, headers, proxy_addr = calls[0]
    query = parse_qs(urlsplit(api_url).query)
    assert query["web_rid"] == ["352031498645"]
    assert query["msToken"] == ["token-fixture"]
    assert query["a_bogus"] == ["sig-fixture"]
    assert headers["referer"] == "https://live.douyin.com/352031498645"
    assert headers["cookie"] == "ttwid=fixture"
    assert proxy_addr == "http://127.0.0.1:8080"
    assert "https://media.example" not in repr(data)


def test_parse_douyin_user_live_status_returns_live_room() -> None:
    status = douyin_web.parse_douyin_user_live_status_payload(
        {
            "status_code": 0,
            "data": [
                {
                    "user_live": [
                        {
                            "user_id": 123456789,
                            "user_id_str": "123456789",
                            "live_status": 1,
                            "room_id": 987654321,
                            "room_id_str": "987654321",
                        }
                    ]
                }
            ],
        },
        expected_user_id="123456789",
    )

    assert status.user_id == "123456789"
    assert status.status == 1
    assert status.provider_room_id == "987654321"
    assert status.record_present is True


def test_parse_douyin_user_live_status_allows_offline_without_web_rid() -> None:
    status = douyin_web.parse_douyin_user_live_status_payload(
        {
            "status_code": 0,
            "data": [
                {
                    "user_live": [
                        {
                            "user_id": 123456789,
                            "live_status": 0,
                        }
                    ]
                }
            ],
        },
        expected_user_id="123456789",
    )

    assert status.status == 0
    assert status.provider_room_id is None
    assert status.record_present is True


def test_parse_douyin_user_live_status_maps_valid_target_absence_to_offline() -> None:
    payload = {
        "status_code": 0,
        "data": [{"user_live": []}],
        "debug_value": "fixture-secret-value",
    }

    status = douyin_web.parse_douyin_user_live_status_payload(
        payload,
        expected_user_id="123456789",
    )

    assert status.user_id == "123456789"
    assert status.status == 0
    assert status.provider_room_id is None
    assert status.record_present is False
    shape = douyin_web.summarize_douyin_user_live_status_payload(
        payload,
        expected_user_id="123456789",
    ).model_dump(mode="json")
    assert shape["classification"] == "TARGET_ABSENT"
    assert shape["data_shape"] == "array"
    assert shape["data_group_count"] == 1
    assert shape["user_live_entry_count"] == 0
    assert shape["expected_user_id_present"] is False
    assert "debug_value" in shape["top_level_keys"]
    assert "fixture-secret-value" not in repr(status)


def test_parse_douyin_user_live_status_keeps_empty_data_unknown() -> None:
    payload = {
        "status_code": 0,
        "data": [],
        "debug_value": "fixture-secret-value",
    }

    with pytest.raises(PlatformError) as absent:
        douyin_web.parse_douyin_user_live_status_payload(
            payload,
            expected_user_id="123456789",
        )

    assert absent.value.code == ErrorCode.TARGET_ABSENT
    assert absent.value.details is not None
    shape = absent.value.details["response_shape"]
    assert shape["classification"] == "TARGET_ABSENT"
    assert shape["data_shape"] == "array"
    assert shape["data_group_count"] == 0
    assert "fixture-secret-value" not in repr(absent.value.to_public_dict())


@pytest.mark.parametrize(
    "payload",
    [
        {"status_code": 0, "data": {}},
        {"status_code": 0, "data": [{"unexpected": []}]},
        {"status_code": 0, "data": [{"user_live": []}, {"unexpected": []}]},
        {"data": []},
    ],
)
def test_parse_douyin_user_live_status_maps_invalid_structure_to_schema_changed(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(PlatformError) as changed:
        douyin_web.parse_douyin_user_live_status_payload(
            payload,
            expected_user_id="123456789",
        )

    assert changed.value.code == ErrorCode.SCHEMA_CHANGED
    assert changed.value.details is not None
    assert changed.value.details["response_shape"]["classification"] == "STRUCTURE_INVALID"


def test_parse_douyin_user_live_status_attaches_shape_to_invalid_target_fields() -> None:
    payload = {
        "status_code": 0,
        "data": [
            {
                "user_live": [
                    {
                        "user_id": 123456789,
                    }
                ]
            }
        ],
    }

    with pytest.raises(PlatformError) as changed:
        douyin_web.parse_douyin_user_live_status_payload(
            payload,
            expected_user_id="123456789",
        )

    assert changed.value.code == ErrorCode.SCHEMA_CHANGED
    assert changed.value.details is not None
    shape = changed.value.details["response_shape"]
    assert shape["classification"] == "EXPECTED_USER_PRESENT"
    assert shape["matched_live_status"] is None


def test_parse_douyin_reflow_resolves_web_rid_and_verifies_identity() -> None:
    room = douyin_web.parse_douyin_reflow_payload(
        {
            "status_code": 0,
            "data": {
                "room": {
                    "id": 987654321,
                    "id_str": "987654321",
                    "status": 2,
                    "title": "fixture live",
                    "owner": {
                        "sec_uid": "sec-fixture",
                        "web_rid": 434577089759,
                        "nickname": "fixture anchor",
                    },
                }
            },
        },
        expected_provider_room_id="987654321",
        expected_sec_uid="sec-fixture",
    )

    assert room.web_rid == "434577089759"
    assert room.provider_room_id == "987654321"
    assert room.status == 2
    assert room.anchor_sec_uid == "sec-fixture"

    with pytest.raises(PlatformError) as mismatch:
        douyin_web.parse_douyin_reflow_payload(
            {
                "status_code": 0,
                "data": {
                    "room": {
                        "id_str": "987654321",
                        "status": 2,
                        "owner": {
                            "sec_uid": "different-sec-uid",
                            "web_rid": "434577089759",
                        },
                    }
                },
            },
            expected_provider_room_id="987654321",
            expected_sec_uid="sec-fixture",
        )

    assert mismatch.value.code == ErrorCode.TARGET_MISMATCH


def test_builtin_a_bogus_signer_is_used_without_external_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    _install_response(monkeypatch, _live_response(), calls)

    asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            cookies="ttwid=fixture; msToken=token-from-cookie",
        )
    )

    query = parse_qs(urlsplit(calls[0][0]).query)
    assert len(query["a_bogus"][0]) > 80
    assert query["msToken"] == ["token-from-cookie"]


def test_douyin_origin_codec_is_appended_without_breaking_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    payload = _live_response(
        stream_payload=_stream_payload(
            hls="https://media.example/origin.m3u8?foo=1&keep=2",
            flv="https://media.example/origin.flv?foo=1",
            codec="avc1.640028",
        )
    )
    _install_response(monkeypatch, payload, calls)
    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")

    data = asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            cookies="ttwid=fixture",
        )
    )

    origin = next(item for item in data.hls_candidates if item.quality == "ORIGIN")
    origin_url = urlsplit(origin.access_reference.get_secret_value())
    origin_query = parse_qs(origin_url.query)
    assert origin_query["foo"] == ["1"]
    assert origin_query["keep"] == ["2"]
    assert origin_query["codec"] == ["avc1.640028"]


def test_douyin_live_core_fallback_and_non_live_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    stream_data = json.dumps(
        _stream_payload(
            hls="https://media.example/core.m3u8",
            flv="https://media.example/core.flv",
            codec=None,
        )
    )
    payload = _live_response()
    room_data = payload["data"]["data"][0]
    room_data["stream_url"] = {
        "live_core_sdk_data": {"pull_data": {"stream_data": stream_data}},
        "pull_datas": {},
        "hls_pull_url_map": {},
        "flv_pull_url": {},
    }
    _install_response(monkeypatch, payload, calls)
    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")

    live_data = asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            cookies="ttwid=fixture",
        )
    )
    assert live_data.hls_candidates[0].quality == "ORIGIN"

    calls.clear()
    _install_response(monkeypatch, _live_response(status=0, include_stream=False), calls)
    offline_data = asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            cookies="ttwid=fixture",
        )
    )
    assert offline_data.status == 0
    assert not offline_data.flv_candidates
    assert not offline_data.hls_candidates


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"data": {"user": {}, "data": []}}, ErrorCode.UNSUPPORTED_LIVE_FORMAT),
        (
            {
                "data": {
                    "user": {"nickname": "fixture", "sec_uid": "sec-fixture"},
                    "data": [{"status": 2, "stream_url": {}}],
                }
            },
            ErrorCode.UNSUPPORTED_LIVE_FORMAT,
        ),
    ],
)
def test_douyin_empty_room_or_missing_stream_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    code: ErrorCode,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    _install_response(monkeypatch, payload, calls)
    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")

    with pytest.raises(PlatformError) as context:
        asyncio.run(
            douyin_web.get_douyin_web_stream_data(
                "https://live.douyin.com/352031498645",
                cookies="ttwid=fixture",
            )
        )

    assert context.value.code == code


def test_douyin_cookie_requirement_and_identity_mismatch_are_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str], str | None]] = []
    _install_response(monkeypatch, _live_response(sec_uid="other"), calls)

    with pytest.raises(PlatformError) as cookie_error:
        asyncio.run(
            douyin_web.get_douyin_web_stream_data(
                "https://live.douyin.com/352031498645",
            )
        )
    assert cookie_error.value.code == ErrorCode.AUTH_EXPIRED

    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")
    data = asyncio.run(
        douyin_web.get_douyin_web_stream_data(
            "https://live.douyin.com/352031498645",
            cookies="ttwid=fixture",
        )
    )
    with pytest.raises(PlatformError) as owner_error:
        douyin_web.validate_douyin_stream_owner(data, "sec-fixture")
    assert owner_error.value.code == ErrorCode.TARGET_MISMATCH


def test_douyin_url_validation_rejects_foreign_or_non_numeric_room() -> None:
    for url in (
        "http://live.douyin.com/1",
        "https://example.com/1",
        "https://live.douyin.com/not-a-room",
        "https://live.douyin.com/1/extra",
    ):
        with pytest.raises(PlatformError) as context:
            douyin_web.normalize_douyin_live_url(url)
        assert context.value.code == ErrorCode.INVALID_INPUT


def test_douyin_risk_control_or_non_json_is_not_a_fake_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_request(
        api_url: str,
        headers: dict[str, str] | None,
        proxy_addr: str | None,
    ) -> str:
        return "<html>risk control</html>"

    monkeypatch.setattr(douyin_web, "_async_request_text", fake_request)
    douyin_web.configure_douyin_ab_signer(lambda query, user_agent: "sig-fixture")

    with pytest.raises(PlatformError) as context:
        asyncio.run(
            douyin_web.get_douyin_web_stream_data(
                "https://live.douyin.com/352031498645",
                cookies="ttwid=fixture",
            )
        )

    assert context.value.code == ErrorCode.SCHEMA_CHANGED
