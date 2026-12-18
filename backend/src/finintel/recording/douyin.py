"""仅接受当前房间授权页面的 web/enter 数据，媒体地址只在内存使用。"""

from datetime import UTC, datetime

from finintel.auth.bili_media import media_host
from finintel.collection.rooms import _paired, _success

from .candidates import _expiry
from .preflight import PreflightBlocked


def douyin_flv(
    payload: dict[str, object], sec_uid: str, provider_room_id: str, web_rid: str
) -> str:
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    rooms = data.get("data")
    if not isinstance(rooms, list) or len(rooms) != 1 or not isinstance(rooms[0], dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    room = rooms[0]
    owner = room.get("owner")
    user = data.get("user")
    if (
        type(room.get("status")) is not int
        or room["status"] != 2
        or _paired(room, "id") != provider_room_id
        or not isinstance(owner, dict)
        or owner.get("sec_uid") != sec_uid
        or str(owner.get("web_rid") or web_rid) != web_rid
        or (isinstance(user, dict) and user.get("sec_uid") not in (None, "", sec_uid))
    ):
        raise PreflightBlocked("TARGET_MISMATCH")
    stream = room.get("stream_url")
    if not isinstance(stream, dict) or any(
        obj.get(k)
        for obj in (room, stream)
        for k in (
            "drm",
            "is_drm",
            "is_paid",
            "is_pay",
            "is_locked",
            "is_encrypted",
            "encrypt",
            "need_login",
            "is_private",
            "room_auth_status_blocked",
        )
    ):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    urls = stream.get("flv_pull_url")
    if isinstance(urls, dict):
        for quality in ("SD1", "SD2", "HD1", "FULL_HD1", "ORIGIN"):
            url = urls.get(quality)
            if not isinstance(url, str):
                continue
            try:
                media_host(url, "douyin")
            except ValueError:
                continue
            expiry = _expiry(url)
            if not expiry or expiry > datetime.now(UTC):
                return url
    raise PreflightBlocked("FLV_UNAVAILABLE")
