"""仅接受当前房间授权页面的 web/enter 数据，媒体地址只在内存使用。"""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit

from finintel.auth.bili_media import DouyinHostRejected, media_host
from finintel.collection.rooms import Observation, _paired, _success, _title, decimal_id

from .bili_sources import preferred_routes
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


def _check_target(
    room: dict[str, object], user: object, sec_uid: str, provider_room_id: str, web_rid: str
) -> None:
    if type(room.get("status")) is not int:
        raise PreflightBlocked("ENTER_STATUS_INVALID")
    if room["status"] != 2:
        raise PreflightBlocked("ENTER_NOT_LIVE")
    _check_room_identity(room, user, sec_uid, provider_room_id, web_rid)


def _check_room_identity(
    room: dict[str, object], user: object, sec_uid: str, provider_room_id: str, web_rid: str
) -> None:
    room_id = _paired(room, "id")
    if room_id is None:
        raise PreflightBlocked("ENTER_ROOM_INVALID")
    if room_id != provider_room_id:
        raise PreflightBlocked("ENTER_ROOM_MISMATCH")
    _check_anchor(room, user, sec_uid, web_rid)


def _check_anchor(room: dict[str, object], user: object, sec_uid: str, web_rid: str) -> None:
    # reflow 已核验 owner。web/enter 的主播可在 data.user 或 room.owner，
    # 不允许用其中一个匹配的字段掩盖另一个来源的矛盾。
    matched = False
    for source in (user, room.get("owner")):
        if source is None:
            continue
        if not isinstance(source, dict):
            raise PreflightBlocked("ENTER_ANCHOR_INVALID")
        uid = source.get("sec_uid")
        if uid not in (None, ""):
            if not isinstance(uid, str) or uid != sec_uid:
                raise PreflightBlocked("ENTER_ANCHOR_MISMATCH")
            matched = True
        rid = source.get("web_rid")
        if rid not in (None, "") and decimal_id(rid) != web_rid:
            raise PreflightBlocked("ENTER_BINDING_MISMATCH")
    if not matched:
        raise PreflightBlocked("ENTER_ANCHOR_MISSING")


def douyin_enter_ended(
    payload: dict[str, object], sec_uid: str, provider_room_id: str, web_rid: str
) -> bool:
    """严格确认已知当次房间的明确结束状态。"""
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        return False
    rooms = data.get("data")
    if not isinstance(rooms, list) or len(rooms) != 1 or not isinstance(rooms[0], dict):
        return False
    room = rooms[0]
    if room.get("status") != 4 or type(room.get("status")) is not int:
        return False
    if _blocked(room) or _blocked(data) or _blocked(payload):
        return False
    try:
        _check_room_identity(room, data.get("user"), sec_uid, provider_room_id, web_rid)
    except PreflightBlocked:
        return False
    return True


def douyin_enter_observation(payload: dict[str, object], sec_uid: str, web_rid: str) -> Observation:
    """官方 web/enter 已核验的房间状态，与可用媒体轨独立处理。"""
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    rooms = data.get("data")
    if not isinstance(rooms, list) or len(rooms) != 1 or not isinstance(rooms[0], dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    room = rooms[0]
    if type(room.get("status")) is not int:
        raise PreflightBlocked("ENTER_STATUS_INVALID")
    _check_anchor(room, data.get("user"), sec_uid, web_rid)
    if _blocked(room) or _blocked(data) or _blocked(payload):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    if room["status"] == 4:
        return Observation("OFFLINE")
    if room["status"] != 2:
        raise PreflightBlocked("ENTER_STATUS_INVALID")
    room_id = _paired(room, "id")
    if not room_id:
        raise PreflightBlocked("ENTER_ROOM_INVALID")
    return Observation(
        "LIVE",
        room_id,
        web_rid,
        title=_title(room.get("title")),
        source=payload,
        source_kind="enter",
    )


def douyin_enter_room_candidate(payload: dict[str, object]) -> str | None:
    """未核验身份的当次房间号只供独立官方 reflow 复核，不能启动录制。"""
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        return None
    rooms = data.get("data")
    if not isinstance(rooms, list) or len(rooms) != 1 or not isinstance(rooms[0], dict):
        return None
    room = rooms[0]
    if type(room.get("status")) is not int or room["status"] != 2:
        return None
    if _blocked(room) or _blocked(data) or _blocked(payload):
        return None
    return _paired(room, "id")


def _object(raw: object) -> dict[str, object]:
    if isinstance(raw, str) and len(raw) <= 512 * 1024:
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
    return raw if isinstance(raw, dict) else {}


def _hevc(codec: object) -> bool:
    return isinstance(codec, str) and codec.lower() in {"h265", "h.265", "hevc", "hev1", "hvc1"}


def _sdk_urls(
    stream: dict[str, object], *, hls: bool = False
) -> Iterator[tuple[str, object, bool]]:
    # 同一房间的官网播放器描述。只选主轨，保留原签名，不跟随其他 URL 字段。
    pulls = stream.get("pull_datas")
    core = stream.get("live_core_sdk_data")
    sources: list[object] = []
    if isinstance(pulls, dict) and len(pulls) <= 16:
        sources.extend(pulls.values())
    if isinstance(core, dict) and not _blocked(core):
        sources.append(core.get("pull_data"))
    for source in sources:
        if not isinstance(source, dict) or _blocked(source):
            continue
        raw = _object(source.get("stream_data"))
        if _blocked(raw):
            continue
        tracks = raw.get("data")
        if not isinstance(tracks, dict) or _blocked(tracks):
            continue
        for quality in ("sd", "ld", "hd", "uhd", "origin"):
            track = tracks.get(quality)
            if isinstance(track, dict) and not _blocked(track):
                main = track.get("main")
                if isinstance(main, dict) and not _blocked(main):
                    params = _object(main.get("sdk_params"))
                    yield quality, main.get("hls" if hls else "flv"), _hevc(params.get("VCodec"))


def _urls(stream: dict[str, object], *, hls: bool = False) -> Iterator[tuple[object, bool, int]]:
    # 保留试录枚举顺序。自动录制在合并同址编码限制后按档位排序。
    urls = stream.get("hls_pull_url_map" if hls else "flv_pull_url")
    if isinstance(urls, dict):
        for name, rank in (("SD1", 2), ("SD2", 1), ("HD1", 3), ("FULL_HD1", 4), ("ORIGIN", 5)):
            yield urls.get(name), False, rank
    ranks = {"origin": 5, "uhd": 4, "hd": 3, "sd": 2, "ld": 1}
    for quality, url, hevc in _sdk_urls(stream, hls=hls):
        yield url, hevc, ranks[quality]


def douyin_reflow_as_enter(
    payload: dict[str, object],
    sec_uid: str,
    provider_room_id: str,
    web_rid: str,
) -> dict[str, object]:
    """把已核验的 reflow 房间用于同一条录制媒体门禁。

    reflow 与 web/enter 都是官方只读接口，但开播状态传播不同步时，
    reflow 可以先返回完整房间与媒体轨道。这里不直接信任响应：长期房间、
    主播、当次场次、LIVE 状态、访问限制和后续 FLV 主机检查全部复用原有
    ``douyin_flvs`` 门禁。
    """
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        raise PreflightBlocked("REFLOW_UNAVAILABLE")
    room = data.get("room")
    owner = room.get("owner") if isinstance(room, dict) else None
    if not isinstance(room, dict) or not isinstance(owner, dict):
        raise PreflightBlocked("REFLOW_UNAVAILABLE")
    if type(room.get("status")) is not int:
        raise PreflightBlocked("REFLOW_UNAVAILABLE")
    if room["status"] != 2:
        raise PreflightBlocked("REFLOW_NOT_LIVE")
    rid = decimal_id(owner.get("web_rid"))
    if rid != web_rid:
        raise PreflightBlocked("REFLOW_BINDING_MISMATCH")
    _check_target(room, owner, sec_uid, provider_room_id, web_rid)
    stream = room.get("stream_url")
    if _blocked(room) or _blocked(data) or _blocked(payload):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    if not isinstance(stream, dict):
        raise PreflightBlocked("REFLOW_STREAM_MISSING")
    if _blocked(stream):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    return {"status_code": 0, "data": {"data": [room], "user": owner}}


def douyin_flvs(
    payload: dict[str, object],
    sec_uid: str,
    provider_room_id: str,
    web_rid: str,
    *,
    attempt: int = 0,
    automatic: bool = False,
    include_hls: bool = False,
    preferred_host: str | None = None,
    discouraged_hosts: set[str] | None = None,
) -> list[str]:
    """返回当前授权响应内全部通过安全核验的 AVC 候选，并按重连次数轮换起点。"""
    data = payload.get("data")
    if not _success(payload, "status_code") or not isinstance(data, dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    rooms = data.get("data")
    if not isinstance(rooms, list) or len(rooms) != 1 or not isinstance(rooms[0], dict):
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    room = rooms[0]
    _check_target(room, data.get("user"), sec_uid, provider_room_id, web_rid)
    stream = room.get("stream_url")
    if _blocked(room) or _blocked(data) or _blocked(payload):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    if not isinstance(stream, dict):
        raise PreflightBlocked("ENTER_STREAM_MISSING")
    if _blocked(stream):
        raise PreflightBlocked("ACCESS_UNAVAILABLE")
    # 同一地址可能同时在直链和 SDK 主轨中。保留原签名，合并编码提示后再轮换。
    rejected_hosts: set[str] = set()
    verified: dict[str, bool] = {}
    now = datetime.now(UTC)
    from finintel.auth.hls_media import hls_host

    qualities: dict[str, int] = {}
    ordered = list(_urls(stream))
    if include_hls and automatic:
        ordered.extend(_urls(stream, hls=True))
    for url, hevc, rank in ordered:
        if not isinstance(url, str):
            continue
        # 仅升级首部协议。路径、编码、查询串及其中可能出现的 http:// 均原样保留。
        if url.startswith("http://"):
            url = "https://" + url[7:]
        try:
            if urlsplit(url).path.endswith(".m3u8") and include_hls and automatic:
                hls_host(url, "douyin")
            else:
                media_host(url, "douyin", trusted_cdn=automatic)
            params = parse_qsl(urlsplit(url).query, max_num_fields=128)
        except DouyinHostRejected as exc:
            rejected_hosts.add(str(exc))
            continue
        except ValueError:
            continue
        expiry = _expiry(url)
        if not expiry or expiry > now:
            qualities[url] = max(rank, qualities.get(url, 0))
            verified[url] = (
                verified.get(url, False)
                or hevc
                or any(_hevc(v) for k, v in params if k.lower() in ("codec", "vcodec"))
            )
    candidates = [url for url, hevc in verified.items() if not hevc]
    if not candidates:
        if verified:
            raise PreflightBlocked("ENTER_HEVC_ONLY")
        if rejected_hosts:
            logging.getLogger(__name__).warning(
                "抖音 FLV 主机拒绝 reason=%s", ",".join(sorted(rejected_hosts))
            )
        raise PreflightBlocked("FLV_UNAVAILABLE")
    # FLV 始终优先，分别在同协议的候选中轮换，明确回退由录制监管决定。
    flvs = [url for url in candidates if not urlsplit(url).path.endswith(".m3u8")]
    hls_urls = [url for url in candidates if urlsplit(url).path.endswith(".m3u8")]
    result = []
    for group in (flvs, hls_urls):
        if group:
            offset = attempt % len(group)
            rotated = group[offset:] + group[:offset]
            if automatic:
                rotated = preferred_routes(
                    rotated,
                    preferred_host if group is flvs else None,
                    discouraged_hosts,
                    qualities=qualities,
                )
            result.extend(rotated)
    return result


def douyin_enter_live(
    payload: dict[str, object],
    sec_uid: str,
    web_rid: str,
    *,
    automatic: bool = False,
) -> tuple[str, str | None, list[str]]:
    """从官方 enter 响应独立确认 LIVE 场次并返回已核验的媒体候选。

    数字 UID 状态与房间接口可能不同步。已核验长期房间的 enter 响应本身包含
    当次房间、主播、绑定和访问状态，可由其唯一房间号执行同一严格门禁，不依赖
    较慢的状态接口先返回当次房间号。结构不符仍按原错误分类拒绝。
    """
    data = payload.get("data")
    rooms = data.get("data") if isinstance(data, dict) else None
    room = rooms[0] if isinstance(rooms, list) and len(rooms) == 1 else None
    provider_room_id = _paired(room, "id") if isinstance(room, dict) else None
    urls = douyin_flvs(
        payload,
        sec_uid,
        provider_room_id or "",
        web_rid,
        automatic=automatic,
        include_hls=automatic,
    )
    assert provider_room_id is not None
    assert isinstance(room, dict)
    return provider_room_id, _title(room.get("title")), urls


def douyin_flv(
    payload: dict[str, object],
    sec_uid: str,
    provider_room_id: str,
    web_rid: str,
    *,
    attempt: int = 0,
    automatic: bool = False,
) -> str:
    """返回本次运行的首选 FLV 候选；兼容现有调用与诊断。"""
    return douyin_flvs(
        payload,
        sec_uid,
        provider_room_id,
        web_rid,
        attempt=attempt,
        automatic=automatic,
    )[0]
