"""通过受限媒体出口读取官方 HLS，原始完整分片直接进入统一输入缓冲。"""

import asyncio
import hashlib
import re
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from finintel.auth.bili_media import (
    MEDIA_DENIED,
    MEDIA_LIMITED,
    MEDIA_OK,
    MEDIA_REDIRECT_REJECTED,
)
from finintel.auth.hls_media import PLAYLIST_LIMIT, SEGMENT_LIMIT, hls_host, hls_reference
from finintel.auth.platform_credentials import Platform
from finintel.auth.poll_errors import Limited

from .media_progress import MEDIA_IDLE_SECONDS, MediaStalled
from .preflight import PreflightBlocked


class HlsNetworkFailure(ConnectionError):
    """固定诊断码，不携带媒体地址、签名、响应正文。"""


@dataclass(frozen=True)
class MediaPlaylist:
    sequence: int
    target: float
    urls: tuple[str, ...]
    init: str | None
    ended: bool
    discontinuities: tuple[int, ...] = ()

    @property
    def format(self) -> str:
        return "mp4" if self.init else "mpegts"


def _attributes(value: str) -> dict[str, str]:
    result = {}
    for pair in re.finditer(r'([A-Z0-9-]+)=("[^"\r\n]*"|[^,]+)(?:,|$)', value):
        key, item = pair.groups()
        if key in result:
            raise ValueError("HLS 属性重复")
        result[key] = item.strip('"')
    return result


def parse_playlist(data: bytes, url: str, platform: Platform) -> MediaPlaylist | tuple[str, ...]:
    if len(data) > PLAYLIST_LIMIT:
        raise ValueError("HLS 清单超过容量")
    lines = [line.strip() for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    if not lines or lines[0] != "#EXTM3U" or len(lines) > 10000:
        raise ValueError("HLS 清单无效")
    variants = []
    sequence, target, init, ended = 0, 0.0, None, False
    urls: list[str] = []
    discontinuities = []
    discontinuity = False
    segment = False
    variant: bool | str = False
    for line in lines[1:]:
        if line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")):
            if _attributes(line.partition(":")[2]).get("METHOD") != "NONE":
                raise PreflightBlocked("ACCESS_UNAVAILABLE")
        elif line.startswith(("#EXT-X-BYTERANGE", "#EXT-X-I-FRAMES-ONLY", "#EXT-X-GAP")):
            raise ValueError("HLS 清单含未支持的媒体范围")
        elif line == "#EXT-X-DISCONTINUITY":
            discontinuity = True
        elif line.startswith("#EXT-X-STREAM-INF:"):
            if variant or segment:
                raise ValueError("HLS 轨道清单无效")
            info = _attributes(line.partition(":")[2])
            codecs = [
                value.strip().lower()
                for value in info.get("CODECS", "").split(",")
                if value.strip()
            ]
            variant = True
            if (
                "AUDIO" in info
                or "VIDEO" in info
                or (
                    codecs
                    and (
                        not any(c.startswith(("avc1.", "avc3.")) for c in codecs)
                        or not all(c.startswith(("avc1.", "avc3.", "mp4a.")) for c in codecs)
                    )
                )
            ):
                # 不连接独立音轨或非 AVC 候选。
                variant = "skip"
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            target = float(line.partition(":")[2])
        elif line.startswith("#EXT-X-MAP:"):
            info = _attributes(line.partition(":")[2])
            if "BYTERANGE" in info or init is not None or not info.get("URI"):
                raise ValueError("HLS 初始化片段无效")
            init = hls_reference(url, info["URI"], platform)
        elif line.startswith("#EXTINF:"):
            if segment or variant or not 0 < float(line.partition(":")[2].split(",")[0]) <= 60:
                raise ValueError("HLS 分片时长无效")
            segment = True
        elif line == "#EXT-X-ENDLIST":
            ended = True
        elif not line.startswith("#"):
            if variant:
                if variant != "skip":
                    variants.append(hls_reference(url, line, platform))
                variant = False
            elif segment:
                if discontinuity:
                    discontinuities.append(len(urls))
                    discontinuity = False
                urls.append(hls_reference(url, line, platform))
                segment = False
            else:
                raise ValueError("HLS 未声明媒体资源")
    if variants and not urls and not segment and not variant:
        return tuple(variants)
    if (
        not urls
        or variants
        or segment
        or variant
        or not 0 < target <= 60
        or not 0 <= sequence < 2**63
    ):
        raise ValueError("HLS 媒体清单无效")
    return MediaPlaylist(
        sequence,
        target,
        tuple(urls),
        init,
        ended,
        tuple(sequence + index for index in discontinuities),
    )


async def fetch_resource(
    socket: Path, scope: UUID, room: str, url: str, platform: Platform
) -> tuple[str, bytes]:
    hls_host(url, platform)
    try:
        reader, writer = await asyncio.open_unix_connection(socket)
    except OSError as exc:
        raise HlsNetworkFailure("EGRESS_UNAVAILABLE") from exc
    try:
        async with asyncio.timeout(35):
            writer.write(f"{scope} {room} HLS {url}\n".encode("ascii"))
            await writer.drain()
            status = await reader.readexactly(4)
            if status == MEDIA_LIMITED:
                raise Limited()
            if status == MEDIA_DENIED:
                raise PreflightBlocked("ACCESS_UNAVAILABLE")
            if status == MEDIA_REDIRECT_REJECTED:
                raise PreflightBlocked("HLS_REFERENCE_REJECTED")
            if status != MEDIA_OK:
                raise HlsNetworkFailure("RESOURCE_UNAVAILABLE")
            address_size, size = map(int, (await reader.readline()).split())
            limit = PLAYLIST_LIMIT if url.split("?", 1)[0].endswith(".m3u8") else SEGMENT_LIMIT
            if not 0 < address_size <= 8192 or not 0 < size <= limit:
                raise ValueError("HLS 响应尺寸无效")
            final = (await reader.readexactly(address_size)).decode("ascii")
            hls_host(final, platform)
            return final, await reader.readexactly(size)
    except asyncio.IncompleteReadError as exc:
        raise HlsNetworkFailure("RESPONSE_TRUNCATED") from exc
    finally:
        writer.close()
        # 出口按场次串行；连接结束后等待服务端释放槽位。
        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(2):
                await writer.wait_closed()
        await asyncio.sleep(0.01)


class HlsInput:
    def __init__(
        self,
        url: str,
        platform: Platform,
        fetch: Callable[[str], Awaitable[tuple[str, bytes]]],
        previous: dict[str, object] | None = None,
    ):
        self.url = url
        self.platform = platform
        self.fetch = fetch
        self.initial: MediaPlaylist | None = None
        self.previous = previous
        self.next_sequence: int | None = None
        self.init_digest: bytes | None = None

    @property
    def identity(self) -> str:
        parts = urlsplit(self.url)
        # 签名滚动不改变媒体清单身份，只记录不可逆摘要。
        return hashlib.sha256(f"{parts.netloc.lower()}{parts.path}".encode()).hexdigest()

    def boundary(self) -> dict[str, object] | None:
        if self.next_sequence is None or self.initial is None:
            return None
        return {
            "key": self.identity,
            "next_sequence": self.next_sequence,
            "format": self.initial.format,
        }

    async def probe(self) -> str:
        async with asyncio.timeout(MEDIA_IDLE_SECONDS):
            final, data = await self.fetch(self.url)
        playlist = parse_playlist(data, final, self.platform)
        if isinstance(playlist, tuple):
            # 仅使用官方主清单直接列出的 AVC 复用轨候选。
            for candidate in playlist:
                try:
                    async with asyncio.timeout(MEDIA_IDLE_SECONDS):
                        final, data = await self.fetch(candidate)
                    playlist = parse_playlist(data, final, self.platform)
                    if isinstance(playlist, MediaPlaylist):
                        break
                except (ValueError, ConnectionError, TimeoutError):
                    continue
        if not isinstance(playlist, MediaPlaylist):
            raise ValueError("HLS 无可用媒体轨")
        self.url, self.initial = final, playlist
        self.next_sequence = playlist.sequence
        if (
            self.previous
            and self.previous.get("key") == self.identity
            and self.previous.get("format") == playlist.format
        ):
            previous = self.previous.get("next_sequence")
            if type(previous) is int and previous >= playlist.sequence:
                end = playlist.sequence + len(playlist.urls)
                if previous > end or (playlist.ended and previous == end):
                    raise ValueError("HLS 清单没有新的未录制分片")
                self.next_sequence = previous
        return playlist.format

    def continues(self, prior: "HlsInput") -> bool:
        return bool(
            self.initial is not None
            and prior.initial is not None
            and self.identity == prior.identity
            and self.initial.format == prior.initial.format
            and self.next_sequence == prior.next_sequence
            and self.next_sequence not in self.initial.discontinuities
        )

    async def chunks(
        self, guard: Callable[[], Awaitable[None]], *, prior: "HlsInput | None" = None
    ) -> AsyncIterator[bytes]:
        initial = self.initial
        if initial is None:
            raise ValueError("HLS 尚未核验")
        playlist: MediaPlaylist = initial
        initial_format, init = playlist.format, playlist.init
        assert self.next_sequence is not None
        next_sequence = self.next_sequence
        clock = asyncio.get_running_loop().time
        last_media = clock()
        segment_gaps: deque[float] = deque(maxlen=8)
        init_digest = None
        received = prior is not None

        def media_budget() -> float:
            # 目标分片时长预留一半抖动余量；近期慢分片可以提高预算，仍以完整
            # 分片为进度证据，空清单、初始化和重复下载不重置截止时间。
            expected = 1.5 * playlist.target + min(1.0, playlist.target / 4)
            observed = 1.5 * max(segment_gaps, default=0.0)
            return max(min(6.0, MEDIA_IDLE_SECONDS), min(30.0, max(expected, observed)))

        async def next_resource(url: str) -> tuple[str, bytes]:
            # 同一完整分片的重试、初始化片和空清单共用同一个媒体失新期限。
            # 长目标分片允许更宽预算，但单次网络请求不能越过该期限。
            budget = media_budget()
            try:
                async with asyncio.timeout_at(last_media + budget):
                    return await self.fetch(url)
            except TimeoutError:
                if clock() >= last_media + budget:
                    raise MediaStalled("HLS_MEDIA_STALLED") from None
                raise

        if prior is not None and not self.continues(prior):
            raise ValueError("HLS 续接边界不一致")
        if init:
            await guard()
            _, data = await next_resource(init)
            await guard()
            init_digest = hashlib.sha256(data).digest()
            self.init_digest = init_digest
            if prior is not None:
                if init_digest != prior.init_digest:
                    raise ValueError("HLS 续接初始化配置发生变化")
            else:
                yield data
        while True:
            if playlist.format != initial_format:
                raise ValueError("HLS 初始化或封装发生变化")
            if playlist.init != init:
                if playlist.init is None:
                    raise ValueError("HLS 初始化片段缺失")
                await guard()
                _, data = await next_resource(playlist.init)
                await guard()
                if hashlib.sha256(data).digest() != init_digest:
                    raise ValueError("HLS 初始化配置发生变化")
                init = playlist.init
            if playlist.sequence > next_sequence:
                raise HlsNetworkFailure("WINDOW_MOVED")
            for sequence, url in enumerate(playlist.urls, playlist.sequence):
                if sequence < next_sequence:
                    continue
                if received and sequence in playlist.discontinuities:
                    raise ValueError("HLS 时间轴切换，需在原场次独立续录")
                for attempt in range(3):
                    await guard()
                    try:
                        _, data = await next_resource(url)
                        break
                    except MediaStalled:
                        raise
                    except (ConnectionError, TimeoutError):
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.25 * (2**attempt))
                if initial_format == "mpegts" and (
                    len(data) % 188 or data[::188] != b"G" * (len(data) // 188)
                ):
                    raise ValueError("HLS TS 分片不完整")
                # 下载可能耗时，完整资源交给录制前再次确认同场及授权仍有效。
                await guard()
                yield data
                next_sequence = sequence + 1
                self.next_sequence = next_sequence
                arrived = clock()
                if received:
                    segment_gaps.append(arrived - last_media)
                last_media = arrived
                received = True
            if playlist.ended:
                return
            remaining = last_media + media_budget() - clock()
            if remaining <= 0:
                raise MediaStalled("HLS_MEDIA_STALLED")
            await asyncio.sleep(min(remaining, max(0.5, min(3.0, playlist.target / 2))))
            for attempt in range(3):
                await guard()
                try:
                    final, data = await next_resource(self.url)
                    break
                except MediaStalled:
                    raise
                except (ConnectionError, TimeoutError):
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.25 * (2**attempt))
            parsed = parse_playlist(data, final, self.platform)
            if not isinstance(parsed, MediaPlaylist):
                raise ValueError("HLS 媒体清单变为主清单")
            self.url, playlist = final, parsed
