"""离线候选只保留协议、清晰度与期限，不允许把签名带到结果中。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from finintel.recording.candidates import inspect_candidates

NOW = datetime.fromtimestamp(1800000000, UTC)


def stream(name: str = "http_stream", kind: str = "flv", /, **kwargs: object) -> dict[str, Any]:
    codec = {
        "codec_name": "avc",
        "current_qn": 10000,
        "drm": False,
        "base_url": f"/sample.{kind}",
        "url_info": [{"host": "https://cdn.example", "extra": "?expires=1800000020&sign=sample"}],
        **kwargs,
    }
    return {"protocol_name": name, "format": [{"format_name": kind, "codec": [codec]}]}


def payload(*streams: object, **kwargs: object) -> dict[str, object]:
    return {
        "code": 0,
        "data": {
            "uid": 123,
            "room_id": 456,
            "live_status": 1,
            "is_hidden": False,
            "is_locked": False,
            "encrypted": False,
            "playurl_info": {"playurl": {"stream": list(streams)}},
            **kwargs,
        },
    }


def test_priority_and_recheck() -> None:
    short = stream(url_info=[{"host": "https://cdn.example", "extra": "?expires=1800000005"}])
    ts = stream("http_hls", "ts")
    source = payload(stream("http_hls", "fmp4"), ts, ts, None, short, stream(drm=True))
    result = inspect_candidates(source, "123", "456", NOW)
    assert result.status == "READY"
    assert [x.protocol for x in result.items] == ["FLV", "HLS_TS", "HLS_FMP4"]
    assert "cdn" not in repr(result)
    assert "sign" not in repr(result)
    later = result.at_time(NOW + timedelta(seconds=5))
    assert [x.protocol for x in later.items] == ["HLS_TS", "HLS_FMP4"]
    expired = later.at_time(NOW + timedelta(seconds=20))
    assert expired.status == "EXPIRED"
    assert not expired.at_time(NOW).items
    with pytest.raises(ValueError, match="UTC"):
        result.at_time(datetime(2026, 1, 1))


@pytest.mark.parametrize(
    ("extra", "status"),
    [
        ("?expires=1800000000", "EXPIRED"),
        ("?expires=1799999999", "EXPIRED"),
        ("?expires=1800000000000", "EXPIRY_UNKNOWN"),
        ("?expires=1800000020&expires=1800000000", "EXPIRY_UNKNOWN"),
        ("", "EXPIRY_UNKNOWN"),
        ("?expires=bad", "EXPIRY_UNKNOWN"),
        ("?expires=1800000020#fragment", "UNAVAILABLE"),
    ],
)
def test_lifetime(extra: str, status: str) -> None:
    source = payload(stream(url_info=[{"host": "https://cdn.example", "extra": extra}]))
    result = inspect_candidates(source, "123", "456", NOW)
    assert result.status == status
    assert not result.items


@pytest.mark.parametrize(
    "fields",
    [
        {"uid": 321},
        {"room_id": 654},
        {"live_status": 0},
        {"live_status": 2},
        {"is_hidden": True},
        {"is_locked": None},
        {"encrypted": True, "pwd_verified": True},
    ],
)
def test_access(fields: dict[str, object]) -> None:
    assert (
        inspect_candidates(payload(stream(), **fields), "123", "456", NOW).status == "UNAVAILABLE"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"drm": True},
        {"drm": None},
        {"codec_name": "hevc"},
        {"current_qn": True},
        {"base_url": "//other.example/test"},
        {"url_info": [{"host": "http://cdn.example", "extra": "?expires=1800000020"}]},
        {"url_info": [{"host": "https://user@cdn.example", "extra": "?expires=1800000020"}]},
    ],
)
def test_unsupported(fields: dict[str, object]) -> None:
    assert inspect_candidates(payload(stream(**fields)), "123", "456", NOW).status == "UNAVAILABLE"


@pytest.mark.parametrize("base", ["/live/test.flv?", "/live/test.flv?foo=1&"])
def test_split_query(base: str) -> None:
    extra = [{"host": "https://cdn.example", "extra": "expires=1800000020&sign=fixture"}]
    assert (
        inspect_candidates(payload(stream(base_url=base, url_info=extra)), "123", "456", NOW).status
        == "READY"
    )
    assert (
        inspect_candidates(payload(stream(url_info=extra)), "123", "456", NOW).status
        == "UNAVAILABLE"
    )
