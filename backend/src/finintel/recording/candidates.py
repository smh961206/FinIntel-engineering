"""审查 B 站响应。公开摘要不包含媒体地址。"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from finintel.collection.rooms import bilibili_room

type ProtocolName = Literal["FLV", "HLS_TS", "HLS_FMP4"]
_PROTOCOLS: dict[tuple[str, str], ProtocolName] = {
    ("http_stream", "flv"): "FLV",
    ("http_hls", "ts"): "HLS_TS",
    ("http_hls", "fmp4"): "HLS_FMP4",
}


@dataclass(frozen=True, slots=True)
class Candidate:
    protocol: ProtocolName
    quality: int
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class CandidateReview:
    status: Literal["READY", "EXPIRED", "EXPIRY_UNKNOWN", "UNAVAILABLE"]
    items: tuple[Candidate, ...] = ()

    def at_time(self, now: datetime) -> "CandidateReview":
        """仅缩减候选，不恢复已淘汰的地址。"""
        if now.utcoffset() != timedelta(0):
            raise ValueError("核查时间必须带 UTC 时区")
        if self.status != "READY":
            return self
        valid = tuple(item for item in self.items if item.expires_at > now)
        return CandidateReview("READY" if valid else "EXPIRED", valid)


def _rows(value: object) -> Iterator[dict[str, object]]:
    if isinstance(value, list):
        for row in value:
            if isinstance(row, dict):
                yield row


def _avc_tracks(playurl: dict[str, object]) -> Iterator[tuple[ProtocolName, int, str, object]]:
    for stream in _rows(playurl.get("stream")):
        name = stream.get("protocol_name")
        for fmt in _rows(stream.get("format")):
            kind = fmt.get("format_name")
            if not isinstance(name, str) or not isinstance(kind, str):
                continue
            protocol = _PROTOCOLS.get((name.lower(), kind.lower()))
            if not protocol:
                continue
            for codec in _rows(fmt.get("codec")):
                base = codec.get("base_url")
                quality = codec.get("current_qn")
                if (
                    codec.get("codec_name") != "avc"
                    or codec.get("drm") is not False
                    or type(quality) is not int
                    or quality <= 0
                    or not isinstance(base, str)
                    or not base.startswith("/")
                    or base.startswith("//")
                    or len(base) < 2
                ):
                    continue
                yield protocol, quality, base, codec.get("url_info")


def _entries(playurl: dict[str, object]) -> Iterator[tuple[ProtocolName, int, str]]:
    for protocol, quality, base, urls in _avc_tracks(playurl):
        for info in _rows(urls):
            host, extra = info.get("host"), info.get("extra")
            if (
                not isinstance(host, str)
                or not re.fullmatch(
                    r"https://(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}/?",
                    host,
                )
                or not isinstance(extra, str)
                or (
                    extra
                    and not extra.startswith(("?", "&"))
                    and not (
                        "?" in base
                        and base.endswith(("?", "&"))
                        and re.match(r"[a-zA-Z0-9_-]+=", extra)
                    )
                )
            ):
                continue
            url = host.removesuffix("/") + base + extra
            if re.search(r"[\x00-\x20\x7f#\\]", url) or url.count("?") > 1:
                continue
            yield protocol, quality, url


def _expiry(url: str) -> datetime | None:
    # expires 仅为离线样本约定。未知签名字段不推断寿命。
    try:
        pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True, max_num_fields=128)
    except ValueError:
        return None
    values = [v for k, v in pairs if k.lower() == "expires"]
    if len(values) != 1 or not re.fullmatch(r"[0-9]{10}", values[0]):
        return None
    return datetime.fromtimestamp(int(values[0]), UTC)


def inspect_candidates(
    payload: dict[str, object], mid: str, room_id: str, at: datetime
) -> CandidateReview:
    """仅按本次合成观测判定。READY 不构成后续取流许可。"""
    if at.utcoffset() != timedelta(0):
        raise ValueError("观测时间必须带 UTC 时区")
    observation = bilibili_room(payload, mid)
    data = payload.get("data")
    if (
        observation.status != "LIVE"
        or observation.binding != room_id
        or not isinstance(data, dict)
        or any(data.get(flag) is not False for flag in ("is_hidden", "is_locked", "encrypted"))
    ):
        return CandidateReview("UNAVAILABLE")
    info = data.get("playurl_info")
    playurl = info.get("playurl") if isinstance(info, dict) else None
    if not isinstance(playurl, dict):
        return CandidateReview("UNAVAILABLE")
    seen: set[str] = set()
    items = []
    unknown = False
    for protocol, quality, url in _entries(playurl):
        if url in seen:
            continue
        seen.add(url)
        expires = _expiry(url)
        if expires is None:
            unknown = True
        elif expires > at:
            items.append(Candidate(protocol, quality, expires))
    if not items:
        if unknown:
            return CandidateReview("EXPIRY_UNKNOWN")
        return CandidateReview("EXPIRED" if seen else "UNAVAILABLE")
    priority = tuple(_PROTOCOLS.values())
    items.sort(key=lambda item: (priority.index(item.protocol), -item.quality))
    return CandidateReview("READY", tuple(items))
