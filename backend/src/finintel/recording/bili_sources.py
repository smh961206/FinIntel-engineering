"""只在已核验的直播间内按需展开 FLV 线路。签名仅存在于本次预检内存中。"""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from urllib.parse import urlsplit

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


def route_host_key(url: str) -> str:
    """只持久化已验证候选的主机摘要；签名、查询及场次路径保持在内存中。"""
    host = urlsplit(url).hostname or ""
    return hashlib.sha256(host.encode()).hexdigest()


def preferred_routes(
    urls: list[str],
    key: str | None,
    discouraged: set[str] | None = None,
    *,
    qualities: dict[str, int] | None = None,
) -> list[str]:
    # 同一 CDN 上的多档画质常共享故障。每个优先级内先尝试另一台主机，
    # 再回到原主机的其他签名或画质，保留所有合法候选。
    seen: set[tuple[str, int]] = set()
    ranked = []
    for url in urls:
        host = route_host_key(url)
        failed = discouraged is not None and host in discouraged
        other = key is not None and host != key
        quality = qualities.get(url, 0) if qualities else 0
        ranked.append(((failed, -quality, (host, quality) in seen, other), url))
        seen.add((host, quality))
    ranked.sort(key=lambda item: item[0])
    return [url for _, url in ranked]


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
    prefer_backup: bool = False,
    preferred_host: str | None = None,
    discouraged_hosts: set[str] | None = None,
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

    can_backup = (
        automatic and backup is not None and any(track[0] == "FLV" for track in _avc_tracks(play))
    )
    qualities: dict[str, int] = {}
    flv_urls = []
    entries = list(_entries(play))
    for protocol, quality, url in entries:
        qualities[url] = max(quality, qualities.get(url, 0))
        if protocol == "FLV" and usable(url):
            flv_urls.append(url)
    sources = {url: "PLAY_INFO" for url in flv_urls}
    backup_checked = False
    if prefer_backup and can_backup and not prefer_hls:
        assert backup is not None
        try:
            # 已有最近同账号的正式 PLAY_URL 成功证据，先快速查询新签名；
            # 临时服务故障时仍立即使用主响应的已核验 FLV。
            async with asyncio.timeout(4):
                alternate = await backup()
            backup_urls = list(_backup_urls(alternate, mid, room))
        except (PollTemporary, TimeoutError):
            pass
        except PreflightBlocked as exc:
            if str(exc) != "BACKUP_UNAVAILABLE":
                raise
        else:
            backup_checked = True
            # 参照 DouyinLiveRecorder 的优先 CDN 和末位备用顺序；不猜测地址。
            backup_urls = [url for url in reversed(backup_urls) if usable(url)]
            backup_urls.sort(key=lambda url: "d1--cn-gotcha" not in (urlsplit(url).hostname or ""))
            data_backup = alternate.get("data")
            qn = data_backup.get("current_quality") if isinstance(data_backup, dict) else None
            # 未声明档位时沿用近期成功来源偏好，不把未知档位当成原画。
            fallback = max((qualities[url] for url in flv_urls), default=0)
            for url in backup_urls:
                qualities[url] = qn if type(qn) is int and qn > 0 else fallback
                sources[url] = "PLAY_URL"
            flv_urls = backup_urls + flv_urls
    for url in preferred_routes(flv_urls, preferred_host, discouraged_hosts, qualities=qualities):
        # 等待备用接口或前一线路连接期间，签名可能已失效。
        expires = _expiry(url)
        if expires and expires <= datetime.now(UTC):
            continue
        yield sources[url], url
        if not automatic:
            return
    hls_urls = []
    if automatic:
        from finintel.auth.hls_media import hls_host

        for protocol, _, url in entries:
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
        for url in preferred_routes(hls_urls, None, discouraged_hosts, qualities=qualities):
            yield "PLAY_INFO", url
    # 正常取流先耗尽正式 FLV 和按需取得的备用 FLV。只有明确换线到 HLS
    # 或恢复已确认 HLS 序号时，才让已有 HLS 候选优先于调用额外接口。
    if can_backup and not backup_checked:
        assert backup is not None
        try:
            urls = [url for url in _backup_urls(await backup(), mid, room) if usable(url)]
            for url in preferred_routes(urls, preferred_host, discouraged_hosts):
                yield "PLAY_URL", url
        except PollTemporary:
            if not hls_urls or prefer_hls:
                raise
        except PreflightBlocked as exc:
            if not hls_urls or prefer_hls or str(exc) != "BACKUP_UNAVAILABLE":
                raise
    if not prefer_hls:
        for url in preferred_routes(hls_urls, None, discouraged_hosts, qualities=qualities):
            yield "PLAY_INFO", url
    if not seen:
        raise PreflightBlocked("FLV_UNAVAILABLE")
