"""仅接受当前房间授权页面的 web/enter 数据，媒体地址只在内存使用。"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime

from finintel.auth.bili_media import media_host
from finintel.collection.rooms import _paired, _success

from .candidates import _expiry
from .preflight import PreflightBlocked


def _blocked(obj: dict[str, object]) -> bool:
    return any(
        obj.get(k)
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
    )


def _sdk_urls(stream: dict[str, object]) -> Iterator[object]:
    # 同一房间的官网播放器描述。只选主轨，保留原签名，不跟随其他 URL 字段。
    pulls = stream.get("pull_datas")
    core = stream.get("live_core_sdk_data")
    sources: list[object] = []
    if isinstance(core, dict) and not _blocked(core):
        sources.append(core.get("pull_data"))
    if isinstance(pulls, dict) and len(pulls) <= 16:
        sources.extend(pulls.values())
    for source in sources:
        if not isinstance(source, dict) or _blocked(source):
            continue
        raw = source.get("stream_data")
        if isinstance(raw, str) and len(raw) <= 512 * 1024:
            try:
                raw = json.loads(raw)
            except (ValueError, RecursionError):
                continue
        if not isinstance(raw, dict) or _blocked(raw):
            continue
        tracks = raw.get("data")
        if not isinstance(tracks, dict) or _blocked(tracks):
            continue
        for quality in ("sd", "ld", "hd", "uhd", "origin"):
            track = tracks.get(quality)
            if isinstance(track, dict) and not _blocked(track):
                main = track.get("main")
                if isinstance(main, dict) and not _blocked(main):
                    yield main.get("flv")


def _urls(stream: dict[str, object]) -> Iterator[object]:
    urls = stream.get("flv_pull_url")
    if isinstance(urls, dict):
        for quality in ("SD1", "SD2", "HD1", "FULL_HD1", "ORIGIN"):
            yield urls.get(quality)
    yield from _sdk_urls(stream)


def douyin_flv(
    payload: dict[str, object],
    sec_uid: str,
    provider_room_id: str,
    web_rid: str,
    *,
    attempt: int = 0,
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
    if not isinstance(stream, dict) or _blocked(room) or _blocked(stream):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    candidates: list[str] = []
    now = datetime.now(UTC)
    for url in _urls(stream):
        if not isinstance(url, str) or url in candidates:
            continue
        try:
            media_host(url, "douyin")
        except ValueError:
            continue
        expiry = _expiry(url)
        if not expiry or expiry > now:
            candidates.append(url)
    if not candidates:
        raise PreflightBlocked("FLV_UNAVAILABLE")
    return candidates[attempt % len(candidates)]
