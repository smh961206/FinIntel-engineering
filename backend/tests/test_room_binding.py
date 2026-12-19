"""房间身份、状态与长期标识的离线契约。"""

import pytest

from finintel.collection.accounts import profile_id
from finintel.collection.rooms import bilibili_room, douyin_reflow, douyin_status


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        [{}],
        [{"user_live": []}, {}],
        [{"user_live": [{}]}],
        [{"user_live": [{"user_id": 123, "live_status": True}]}],
        [{"user_live": [{"user_id": 123, "live_status": 1}]}],
        [{"user_live": [{"user_id": 123, "user_id_str": "44", "live_status": 0}]}],
        [{"user_live": [{"user_id": 123, "live_status": 0}, {"user_id": 123, "live_status": 0}]}],
    ],
)
def test_damaged_groups_never_mean_offline(data: object) -> None:
    result = douyin_status({"status_code": 0, "data": data}, "123")
    assert result.status == "UNKNOWN"
    assert result.provider_room_id is None


def test_live_room_never_becomes_long_term_id() -> None:
    entries = [{"user_id": 123, "live_status": 1, "room_id_str": "55"}]
    payload = {"status_code": 0, "data": [{"user_live": entries}]}
    assert douyin_status(payload, "99").status == "OFFLINE"
    live = douyin_status(payload, "123")
    assert live.provider_room_id == "55"
    assert live.binding is None
    owner = {"sec_uid": "correct"}
    room = {"id": 55, "status": 2, "owner": owner, "title": " 今日市场观察 "}
    response = {"status_code": 0, "data": {"room": room}}
    assert douyin_reflow(response, "correct", "55").binding is None
    owner["web_rid"] = "88"
    assert douyin_reflow(response, "wrong", "55").error == "TARGET_MISMATCH"
    assert douyin_reflow(response, "correct", "66").binding is None
    assert douyin_reflow(response, "correct", "55").binding == "88"
    assert douyin_reflow(response, "correct", "55").title == "今日市场观察"
    assert douyin_reflow(response, "correct", "55").source is response
    assert douyin_reflow(response, "wrong", "55").title is None
    assert douyin_reflow(response, "correct", "66").title is None


def test_bilibili_ignores_short_id_and_rejects_other_owner() -> None:
    data = {"uid": 42, "live_status": 0, "short_id": 7}
    payload = {"code": 0, "data": data}
    assert bilibili_room(payload, "42").binding is None
    data["room_id"] = 99
    assert bilibili_room(payload, "43").error == "TARGET_MISMATCH"
    assert bilibili_room(payload, "42").binding == "99"
    with pytest.raises(ValueError, match="主页"):
        profile_id("bilibili", "https://live.bilibili.com/99")
    with pytest.raises(ValueError, match="主页"):
        profile_id("douyin", "https://live.douyin.com/88")


@pytest.mark.parametrize(
    ("live", "status"), [(1, "LIVE"), (0, "OFFLINE"), (2, "OFFLINE"), (None, "UNKNOWN")]
)
def test_bili_direct_requires_saved_number_and_owner(live: int | None, status: str) -> None:
    payload: dict[str, object] = {
        "code": 0,
        "data": {"uid": "42", "room_id": 99, "live_status": live, "title": " B站市场观察 "},
    }
    result = bilibili_room(payload, "42", expected_room_id="99")
    assert result.status == status
    assert result.binding == "99"
    assert result.title == ("B站市场观察" if live == 1 else None)
    for uid, number in (("42", "98"), ("43", "99")):
        bad = bilibili_room(payload, uid, expected_room_id=number)
        assert bad.status == "UNKNOWN"
        assert bad.binding is None
        assert bad.error == "TARGET_MISMATCH"
        assert bad.title is None


@pytest.mark.parametrize("title", [None, "", "  ", 123, "bad\x00title", "\ud800"])
def test_invalid_title_does_not_invalidate_confirmed_live(title: object) -> None:
    result = bilibili_room(
        {"code": 0, "data": {"uid": 42, "room_id": 99, "live_status": 1, "title": title}},
        "42",
    )
    assert result.status == "LIVE"
    assert result.title is None
