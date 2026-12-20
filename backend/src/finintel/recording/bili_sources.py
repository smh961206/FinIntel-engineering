"""只在已核验的直播间内按需展开 FLV 线路。签名仅存在于本次预检内存中。"""

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime

from finintel.auth.bili_media import media_host
from finintel.auth.platform_sessions import SessionBlocked
from finintel.auth.poll_errors import Limited, PollTemporary
from finintel.collection.rooms import decimal_id

from .bili import _parse
from .candidates import _avc_tracks, _entries, _expiry
from .preflight import PreflightBlocked
from .supervisor import MediaPermissionDenied

type PlayReader = Callable[[str, bytes], Awaitable[dict[str, object]]]
type DouyinReflowReader = Callable[[str, str, bytes], Awaitable[dict[str, object]]]


def _check_response(payload: dict[str, object]) -> None:
    code = payload.get("code")
    if code in (-412, -509, 412, 429):
        raise Limited()
    if code == -101:
        raise SessionBlocked("EXPIRED", platform="bilibili")
    if code in (-403, 401, 403):
        raise MediaPermissionDenied("PERMISSION_DENIED")


def _backup_urls(payload: dict[str, object], mid: str, room: str) -> Iterator[str]:
    _check_response(payload)
    data = payload.get("data")
    if type(payload.get("code")) is not int or payload["code"] != 0 or not isinstance(data, dict):
        raise PreflightBlocked("BACKUP_UNAVAILABLE")
    for key, expected in (("room_id", room), ("cid", room), ("uid", mid)):
        if key in data and decimal_id(data[key]) != expected:
            raise PreflightBlocked("TARGET_MISMATCH")
    if "live_status" in data and (type(data["live_status"]) is not int or data["live_status"] != 1):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    if any(
        data.get(k) not in (None, False, 0)
        for k in ("is_hidden", "is_locked", "encrypted", "drm", "is_paid")
    ):
        raise MediaPermissionDenied("PERMISSION_DENIED")
    rows = data.get("durl")
    if isinstance(rows, list):
        for item in rows:
            if isinstance(item, dict) and item.get("drm", False) is False:
                url = item.get("url")
                if isinstance(url, str):
                    yield url


async def bili_routes(
    payload: dict[str, object],
    mid: str,
    room: str,
    *,
    automatic: bool,
    backup: Callable[[], Awaitable[dict[str, object]]] | None,
    prefer_hls: bool = False,
) -> AsyncIterator[tuple[str, str]]:
    _check_response(payload)
    if _parse(payload, mid, room).status != "LIVE":
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    data = payload["data"]
    if not isinstance(data, dict) or data.get("is_paid") or data.get("drm"):
        raise MediaPermissionDenied("PERMISSION_DENIED")
    info = data.get("playurl_info")
    play = info.get("playurl") if isinstance(info, dict) else None
    if not isinstance(play, dict):
        raise PreflightBlocked("FLV_UNAVAILABLE")
    seen: set[str] = set()

    def usable(url: str) -> bool:
        if url in seen:
            return False
        try:
            media_host(url, trusted_cdn=automatic)
        except ValueError:
            return False
        expires = _expiry(url)
        if expires and expires <= datetime.now(UTC):
            return False
        seen.add(url)
        return True

    for protocol, _, url in _entries(play):
        if protocol != "FLV":
            continue
        if usable(url):
            yield "PLAY_INFO", url
            if not automatic:
                return
    hls_urls = []
    if automatic:
        from finintel.auth.hls_media import hls_host

        for protocol, _, url in _entries(play):
            if protocol not in ("HLS_TS", "HLS_FMP4") or url in seen:
                continue
            try:
                hls_host(url, "bilibili")
            except ValueError:
                continue
            expires = _expiry(url)
            if not expires or expires > datetime.now(UTC):
                seen.add(url)
                hls_urls.append(url)
    if prefer_hls:
        for url in hls_urls:
            yield "PLAY_INFO", url
    # 正常取流先耗尽正式 FLV 和按需取得的备用 FLV。只有明确换线到 HLS
    # 或恢复已确认 HLS 序号时，才让已有 HLS 候选优先于调用额外接口。
    if automatic and backup and any(track[0] == "FLV" for track in _avc_tracks(play)):
        try:
            for url in _backup_urls(await backup(), mid, room):
                if usable(url):
                    yield "PLAY_URL", url
        except PollTemporary:
            if not hls_urls or prefer_hls:
                raise
        except PreflightBlocked as exc:
            if not hls_urls or prefer_hls or str(exc) != "BACKUP_UNAVAILABLE":
                raise
    if not prefer_hls:
        for url in hls_urls:
            yield "PLAY_INFO", url
    if not seen:
        raise PreflightBlocked("FLV_UNAVAILABLE")
