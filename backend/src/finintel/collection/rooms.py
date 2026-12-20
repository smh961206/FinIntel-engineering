"""首方响应解析。短号和单次直播标识均不能作为长期房间号。"""

import re
from dataclasses import dataclass, field
from typing import Literal

type Live = Literal["LIVE", "OFFLINE", "UNKNOWN"]


@dataclass(frozen=True, slots=True)
class Observation:
    status: Live = "UNKNOWN"
    provider_room_id: str | None = None
    binding: str | None = None
    error: str | None = None
    title: str | None = None
    # 监控已取得的官方响应只在内存中传给同一轮自动录制，不持久化、不参与日志
    # 或相等性比较；它避免发现直播后再次请求同一个只读接口。
    source: dict[str, object] | None = field(default=None, repr=False, compare=False)
    source_kind: Literal["reflow", "enter", "bili_play_info"] | None = field(
        default=None, repr=False, compare=False
    )


def _title(value: object) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value.strip() or None


def decimal_id(value: object) -> str | None:
    if type(value) not in (str, int):
        return None
    raw = str(value)
    return raw if re.fullmatch(r"[1-9][0-9]*", raw) else None


def _paired(data: dict[str, object], key: str) -> str | None:
    values = {decimal_id(data[k]) for k in (key, key + "_str") if k in data}
    return values.pop() if len(values) == 1 else None


def _success(payload: dict[str, object], field: str) -> bool:
    return type(payload.get(field)) is int and payload[field] == 0


def douyin_status(payload: dict[str, object], uid: str) -> Observation:
    bad = Observation(error="STATUS_UNKNOWN")
    groups = payload.get("data")
    if (
        not decimal_id(uid)
        or not _success(payload, "status_code")
        or not isinstance(groups, list)
        or not groups
    ):
        return bad
    target = None
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("user_live"), list):
            return bad
        for item in group["user_live"]:
            if not isinstance(item, dict):
                return bad
            user = _paired(item, "user_id")
            live = item.get("live_status")
            if not user or type(live) is not int or live not in (0, 1):
                return bad
            room = _paired(item, "room_id") if live else None
            if live and not room:
                return bad
            if user == uid:
                if target is not None:
                    return bad
                target = Observation("LIVE", room) if live else Observation("OFFLINE")
    return target or Observation("OFFLINE")


def douyin_reflow(payload: dict[str, object], sec_uid: str, room_id: str) -> Observation:
    bad = Observation(error="REFLOW_UNKNOWN")
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        return bad
    room = data.get("room")
    if not isinstance(room, dict) or _paired(room, "id") != room_id or not decimal_id(room_id):
        return bad
    owner = room.get("owner")
    if (
        not isinstance(owner, dict)
        or not isinstance(owner.get("sec_uid"), str)
        or not owner["sec_uid"]
    ):
        return bad
    if owner["sec_uid"] != sec_uid:
        return Observation(error="TARGET_MISMATCH")
    rid = decimal_id(owner.get("web_rid"))
    if not rid or type(room.get("status")) is not int:
        return bad
    if room["status"] == 4:
        # 当次房间、主播及长期房间均可核验时，明确结束状态才有独立离线意义。
        return Observation("OFFLINE", room_id, rid)
    if room["status"] != 2:
        return bad
    return Observation(
        "LIVE",
        room_id,
        rid,
        title=_title(room.get("title")),
        source=payload,
        source_kind="reflow",
    )


def bilibili_room(
    payload: dict[str, object], mid: str, *, expected_room_id: str | None = None
) -> Observation:
    data = payload.get("data")
    bad = Observation(error="ROOM_UNKNOWN")
    if not _success(payload, "code") or not isinstance(data, dict):
        return bad
    owner = decimal_id(data.get("uid"))
    number = decimal_id(data.get("room_id"))
    if not owner or not number:
        return bad
    if owner != mid or (expected_room_id is not None and number != expected_room_id):
        return Observation(error="TARGET_MISMATCH")
    live = data.get("live_status")
    if type(live) is not int or live not in (0, 1, 2):
        return Observation(binding=number, error="STATUS_UNKNOWN")
    return Observation(
        "LIVE" if live == 1 else "OFFLINE",
        binding=number,
        title=_title(data.get("title")) if live == 1 else None,
    )
