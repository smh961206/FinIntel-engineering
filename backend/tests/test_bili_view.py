"""普通 BV 的合成详情。验证原始字段校验与授权范围，禁止真实访问。"""

from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from finintel.auth.platform_sessions import SessionBlocked
from finintel.auth.poll_errors import Limited
from finintel.collection.bili_parts import BiliVideo
from finintel.collection.bili_view import BiliViewObservation, normalize_bili_view
from test_bili_refresh import START, VIDEO


def detail(video: BiliVideo, count: int) -> dict[str, Any]:
    return {
        "code": 0,
        "data": {
            "bvid": video.bvid,
            "owner": {"mid": int(video.owner_mid)},
            "state": 0,
            "videos": count,
            "pages": [
                {"cid": i, "page": i, "part": f"标题{i}", "duration": i}
                for i in range(1, count + 1)
            ],
        },
    }


def observed(video: BiliVideo, count: int, at: datetime = START) -> BiliViewObservation:
    return BiliViewObservation(
        at, detail(video, count), {(video, str(i)): "AVAILABLE" for i in range(1, count + 1)}
    )


@pytest.mark.parametrize("count", [1, 20, 21, 33])
def test_complete_view_has_no_twenty_part_limit(count: int) -> None:
    result = normalize_bili_view(VIDEO, observed(VIDEO, count))
    assert result.part_count == len(result.parts) == count
    assert result.parts[-1].cid == str(count)
    assert result.parts[-1].observed_part_no == count
    assert result.parts[-1].duration_ms == count * 1000
    assert all(p.media_sha256 is None for p in result.parts)


def test_use_only_source_fields_and_independent_availability() -> None:
    payload = detail(VIDEO, 3)
    payload["data"]["owner"]["mid"] = VIDEO.owner_mid
    payload["data"]["pages"] = [
        {"page": 1, "cid": "3", "part": "  ", "media_sha256": "a" * 64, "url": "hidden"},
        {"page": 2, "cid": 2, "duration": 0, "availability": "AVAILABLE"},
        {"page": 3, "cid": 1, "part": "  第一段  ", "duration": 10},
    ]
    obs = BiliViewObservation(
        START,
        payload,
        {
            (VIDEO, "3"): "AVAILABLE",
            (VIDEO, "2"): "UNKNOWN",
            (VIDEO, "1"): "UNAVAILABLE",
        },
    )
    result = normalize_bili_view(VIDEO, obs)
    assert [p.cid for p in result.parts] == ["3", "2", "1"]
    assert [p.availability for p in result.parts] == ["AVAILABLE", "UNKNOWN", "UNAVAILABLE"]
    assert [p.duration_ms for p in result.parts] == [None, 0, 10_000]
    assert [p.title for p in result.parts] == [None, None, "第一段"]
    assert result.parts[0].media_sha256 is None
    assert "hidden" not in result.model_dump_json()
    assert "hidden" not in repr(obs)


@pytest.mark.parametrize(
    "patch",
    [
        {"bvid": "BVother"},
        {"owner": {"mid": 102}},
        {"owner": {"mid": True}},
        {"state": -1},
        {"state": False},
        {"redirect_url": "hidden"},
        {"forward": 4},
        {"rights": {"is_stein_gate": 1}},
        {"videos": 0},
        {"videos": True},
        {"videos": "2"},
        {"videos": 1},
        {"pages": []},
        {"pages": None},
    ],
)
def test_wrong_or_incomplete_detail_is_rejected(patch: dict[str, object]) -> None:
    payload = detail(VIDEO, 2)
    payload["data"].update(patch)
    with pytest.raises(ValueError, match=r"详情结构|清单|投稿或作者") as rejected:
        normalize_bili_view(VIDEO, replace(observed(VIDEO, 2), payload=payload))
    assert "hidden" not in str(rejected.value)


@pytest.mark.parametrize("missing", ["owner", "videos", "pages", "bvid", "state"])
def test_required_fields_are_not_inferred(missing: str) -> None:
    payload = detail(VIDEO, 2)
    del payload["data"][missing]
    with pytest.raises(ValueError, match="详情结构"):
        normalize_bili_view(VIDEO, replace(observed(VIDEO, 2), payload=payload))


@pytest.mark.parametrize(
    "patch",
    [
        {"cid": 1},
        {"cid": "1"},
        {"cid": "02"},
        {"cid": False},
        {"cid": 0},
        {"cid": None},
        {"page": 1},
        {"page": True},
        {"page": "2"},
        {"page": 3},
        {"duration": -1},
        {"duration": True},
        {"duration": 1.5},
        {"part": "zero\x00suffix"},
        {"part": {}},
    ],
)
def test_one_bad_page_rejects_the_whole_view(patch: dict[str, object]) -> None:
    payload = detail(VIDEO, 2)
    payload["data"]["pages"][1].update(patch)
    with pytest.raises(ValueError, match=r"详情结构|分 P"):
        normalize_bili_view(VIDEO, replace(observed(VIDEO, 2), payload=payload))


def test_missing_evidence_for_same_cid_in_another_bv_is_rejected() -> None:
    other = BiliVideo(bvid="BVother", owner_mid=VIDEO.owner_mid)
    with pytest.raises(ValueError, match="可用性"):
        normalize_bili_view(
            VIDEO, replace(observed(VIDEO, 1), availability={(other, "1"): "AVAILABLE"})
        )
    with pytest.raises(ValueError, match="时区"):
        normalize_bili_view(VIDEO, observed(VIDEO, 1, START.replace(tzinfo=None)))


@pytest.mark.parametrize(
    "body", [None, [], {}, {"code": False}, {"code": 0.0}, {"code": "0"}, {"code": -404}]
)
def test_missing_or_invalid_envelope(body: object) -> None:
    with pytest.raises(ValueError, match="未成功返回"):
        normalize_bili_view(VIDEO, replace(observed(VIDEO, 1), payload=body))


@pytest.mark.parametrize("code", [-412, -509, -101])
def test_platform_error_precedes_detail_and_excludes_body(code: int) -> None:
    error = SessionBlocked if code == -101 else Limited
    payload = {"code": code, "message": "hidden"}
    with pytest.raises(error) as raised:
        normalize_bili_view(VIDEO, replace(observed(VIDEO, 1), payload=payload))
    assert "hidden" not in str(raised.value)
