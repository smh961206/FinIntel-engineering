"""通过受限媒体出口读取官方 HLS，原始完整分片直接进入统一输入缓冲。"""

import asyncio
import hashlib
import re
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from finintel.auth.bili_media import (
    MEDIA_DENIED,
    MEDIA_FAILURE_DETAILS,
    MEDIA_LIMITED,
    MEDIA_NOT_FOUND,
    MEDIA_OK,
    MEDIA_REDIRECT_REJECTED,
    MEDIA_TEMPORARY,
    read_failure_detail,
)
from finintel.auth.hls_media import (
    PLAYLIST_LIMIT,
    SEGMENT_FIRST_BYTE_SECONDS,
    SEGMENT_LIMIT,
    hls_host,
    hls_reference,
)
from finintel.auth.platform_credentials import Platform
from finintel.auth.poll_errors import Limited

from .media_progress import MEDIA_IDLE_SECONDS, MediaStalled
from .preflight import PreflightBlocked


class HlsNetworkFailure(ConnectionError):
    """固定诊断码，不携带媒体地址、签名、响应正文。"""

    def __init__(self, reason: str):
        if reason not in MEDIA_FAILURE_DETAILS and reason not in {
            "EGRESS_UNAVAILABLE",
            "NO_NEW_MEDIA",
            "RESOURCE_NOT_FOUND",
            "RESOURCE_UNAVAILABLE",
            "RESPONSE_TRUNCATED",
            "WINDOW_MOVED",
        }:
            reason = "NETWORK"
        super().__init__(reason)


@dataclass(frozen=True)
class MediaPlaylist:
    sequence: int
    target: float
    urls: tuple[str, ...]
    init: str | None
    ended: bool
    discontinuities: tuple[int, ...] = ()
    durations: tuple[float, ...] = ()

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
    durations: list[float] = []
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
            duration = float(line.partition(":")[2].split(",")[0])
            if segment or variant or not 0 < duration <= 60:
                raise ValueError("HLS 分片时长无效")
            durations.append(duration)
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
        tuple(durations),
    )


async def fetch_resource(
    socket: Path,
    scope: UUID,
    room: str,
    url: str,
    platform: Platform,
    *,
    short_segment: bool = False,
) -> tuple[str, bytes]:
    hls_host(url, platform)
    try:
        reader, writer = await asyncio.open_unix_connection(socket)
    except OSError as exc:
        raise HlsNetworkFailure("EGRESS_UNAVAILABLE") from exc
    try:
        async with asyncio.timeout(35):
            mode = "HLS_SHORT" if short_segment else "HLS"
            writer.write(f"{scope} {room} {mode} {url}\n".encode("ascii"))
            await writer.drain()
            status = await reader.readexactly(4)
            if status == MEDIA_LIMITED:
                raise Limited()
            if status == MEDIA_DENIED:
                raise PreflightBlocked("ACCESS_UNAVAILABLE")
            if status == MEDIA_REDIRECT_REJECTED:
                raise PreflightBlocked("HLS_REFERENCE_REJECTED")
            if status == MEDIA_NOT_FOUND:
                raise HlsNetworkFailure("RESOURCE_NOT_FOUND")
            if status == MEDIA_TEMPORARY:
                detail = await read_failure_detail(reader)
                raise HlsNetworkFailure(detail if detail != "NETWORK" else "RESOURCE_UNAVAILABLE")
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
    except (asyncio.CancelledError, TimeoutError):
        # 只在主动终止未完成请求时通知出口取消旧请求，并等候同场槽位释放。
        if writer.can_write_eof() and not reader.at_eof():
            with suppress(OSError, RuntimeError, TimeoutError):
                writer.write_eof()
                async with asyncio.timeout(0.25):
                    while await reader.read(65536):
                        pass
        raise
    finally:
        # 完整响应必须立即交给上层；在此等待关闭可能让媒体期限取消已收到的分片。
        writer.close()


class _HlsProgress:
    """等待新序号与下载分片共用有界期限，只有完整分片才能开始下一轮。"""

    def __init__(self, target: float):
        self.gaps: deque[float] = deque(maxlen=8)
        self.warnings = 0
        self.playlist_retries = 0
        self.segment_retries = 0
        self.segment_retry_reason: str | None = None
        self.phase = "PLAYLIST"
        self.start(asyncio.get_running_loop().time(), target)

    def start(self, now: float, target: float) -> None:
        self.last_media = now
        self.repeats = 0
        self.warned = False
        self.downloading = False
        self.retried_playlist = False
        self.playlist_wait = max(2.0, min(4.0, target))
        # 至少容纳一次清单迟发及后续下载；近期真实间隔可放宽预算。重复清单
        # 不能通过修改 TARGETDURATION 延长当前等待期限。
        expected = max(1.5 * MEDIA_IDLE_SECONDS, 2.5 * target, 1.5 * max(self.gaps, default=0))
        self.deadline = now + min(30.0, expected)
        # 至少四次有节奏的实际交付后，才允许备用 FLV 缩短清单等待。
        # 启动时批量读出的历史分片不能作为稳定到达的证据。
        self.early_at = self.deadline
        self.stable_short = len(self.gaps) >= 4 and target <= 5 and min(self.gaps) >= target / 2
        if self.stable_short:
            self.early_at = min(self.deadline, now + max(8.0, 2 * target, 2 * max(self.gaps)))
        # 长分片延后预取，避免在 30 秒失新期限之前就耗尽 15 秒备用地址寿命。
        self.warning_at = max(
            self.deadline - 10, now + min((self.deadline - now) / 2, max(4.0, 1.5 * target))
        )

    def warn(self, callback: Callable[[], None]) -> None:
        self.warned = True
        self.warnings += 1
        callback()

    def remaining(self, now: float) -> float:
        if now >= self.deadline:
            raise MediaStalled("HLS_MEDIA_STALLED")
        return self.deadline - now


class HlsInput:
    def __init__(
        self,
        url: str,
        platform: Platform,
        fetch: Callable[[str], Awaitable[tuple[str, bytes]]],
        previous: dict[str, object] | None = None,
        *,
        short_fetch: Callable[[str], Awaitable[tuple[str, bytes]]] | None = None,
    ):
        self.url = url
        self.platform = platform
        self.fetch = fetch
        self.short_fetch = short_fetch
        self._media_seconds: Decimal | None = Decimal(0)
        self._endlist_consumed = False
        self.initial: MediaPlaylist | None = None
        self.previous = previous
        self.next_sequence: int | None = None
        self.first_sequence: int | None = None
        self.first_discontinuity = False
        self.init_digest: bytes | None = None
        self.standby_ready: Callable[[], bool] | None = None
        self.warn: Callable[[], None] | None = None
        self.recovered: Callable[[], Awaitable[None]] | None = None
        self._progress: _HlsProgress | None = None

    def diagnostics(self) -> dict[str, object]:
        progress = self._progress
        if progress is None:
            return {}
        return {
            "hls_stall_phase": progress.phase,
            "hls_idle_ms": round((asyncio.get_running_loop().time() - progress.last_media) * 1000),
            "hls_budget_ms": round((progress.deadline - progress.last_media) * 1000),
            "hls_playlist_repeats": progress.repeats,
            "hls_next_sequence": self.next_sequence,
            "hls_warning_count": progress.warnings,
            **(
                {"hls_playlist_retries": progress.playlist_retries}
                if progress.playlist_retries
                else {}
            ),
            **(
                {
                    "hls_segment_retries": progress.segment_retries,
                    "hls_segment_retry_reason": progress.segment_retry_reason,
                }
                if progress.segment_retries
                else {}
            ),
        }

    def refresh_deadline(self) -> float:
        """刷新官方地址和探测新清单不能获得新的失新预算。"""
        now = asyncio.get_running_loop().time()
        if self._progress is None:
            return now + 15
        self._progress.remaining(now)
        return min(now + 15, self._progress.deadline)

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
            "first_sequence": self.first_sequence,
            "first_discontinuity": self.first_discontinuity,
            "next_sequence": self.next_sequence,
            "format": self.initial.format,
            "endlist_consumed": self._endlist_consumed,
            # 只统计已交付的 EXTINF，不能用 TARGETDURATION 推算缺失的条目。
            **(
                {"media_duration_ms": round(self._media_seconds * 1000)}
                if self._media_seconds
                else {}
            ),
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
        self.first_sequence = self.next_sequence
        self.first_discontinuity = self.first_sequence in playlist.discontinuities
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
    ) -> AsyncGenerator[bytes, None]:
        initial = self.initial
        if initial is None:
            raise ValueError("HLS 尚未核验")
        playlist: MediaPlaylist = initial
        initial_format, init = playlist.format, playlist.init
        assert self.next_sequence is not None
        next_sequence = self.next_sequence
        loop = asyncio.get_running_loop()
        init_digest = None
        received = prior is not None
        if prior is not None:
            if not self.continues(prior):
                raise ValueError("HLS 续接边界不一致")
            self.first_sequence = prior.first_sequence
            self.first_discontinuity = prior.first_discontinuity
            self._media_seconds = prior._media_seconds
            self._progress = prior._progress
        progress = self._progress or _HlsProgress(playlist.target)
        self._progress = progress

        async def next_resource(
            url: str, phase: str, *, period: float | None = None
        ) -> tuple[str, bytes]:
            now = loop.time()
            remaining = progress.remaining(now)
            progress.phase = phase
            short_fetch = None
            if phase == "SEGMENT" and not progress.downloading:
                # 仅在当前与前片都确认为短片、最近交付稳定、原预算仍能容纳
                # 一次重读时启用。慢片、首片、初始化与同序号续签不缩短期限。
                if (
                    period is not None
                    and period <= 5
                    and progress.stable_short
                    and min(progress.gaps) >= period / 2
                    and max(progress.gaps) <= max(5, 2 * period)
                    and remaining >= SEGMENT_FIRST_BYTE_SECONDS + max(3, period)
                ):
                    short_fetch = self.short_fetch
                # 清单刚更新时，给已发布的下一片一次下载余量。重试同一片不能
                # 反复追加，上一完整分片至本次完成仍最多等待 30 秒。
                progress.downloading = True
                progress.deadline = min(
                    progress.last_media + 30.0, max(progress.deadline, now + MEDIA_IDLE_SECONDS)
                )
            warning = None
            if self.warn is not None and not progress.warned:
                if now >= progress.warning_at:
                    progress.warn(self.warn)
                else:
                    # 只通知旁路预取，保留正在读取的同一响应。
                    warning = loop.call_at(progress.warning_at, progress.warn, self.warn)
            early = None
            # 清单请求可能卡在半开的连接上。留出一次串行重读的时间，
            # 不取消已公布分片的下载，不因重读而改变序号或延长媒体期限。
            retry_at = now + progress.playlist_wait
            short_read = (
                phase == "PLAYLIST"
                and received
                and not progress.retried_playlist
                and retry_at + 1.5 < progress.early_at
            )
            try:
                async with asyncio.timeout_at(
                    retry_at if short_read else progress.deadline
                ) as timer:
                    if phase == "PLAYLIST" and progress.early_at < progress.deadline:

                        def check_standby() -> None:
                            if not timer.expired() and self.standby_ready and self.standby_ready():
                                progress.deadline = loop.time()
                                timer.reschedule(progress.deadline)

                        early = loop.call_at(progress.early_at, check_standby)
                    if short_fetch is not None:
                        try:
                            return await short_fetch(url)
                        except HlsNetworkFailure as exc:
                            if str(exc) == "RESPONSE_TRUNCATED":
                                # 旧出口不认识 HLS_SHORT 时关闭连接，本输入退回原协议。
                                self.short_fetch = None
                            raise
                    return await self.fetch(url)
            except TimeoutError:
                progress.remaining(loop.time())
                if short_read and timer.expired():
                    progress.retried_playlist = True
                    progress.playlist_retries += 1
                    if self.warn and not progress.warned:
                        progress.warn(self.warn)
                raise
            finally:
                if early is not None:
                    early.cancel()
                if warning is not None:
                    warning.cancel()

        if init:
            await guard()
            _, data = await next_resource(init, "INIT")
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
                _, data = await next_resource(playlist.init, "INIT")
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
                duration = (
                    playlist.durations[sequence - playlist.sequence] if playlist.durations else None
                )
                period = max(playlist.target, duration) if duration is not None else None
                rescue = False
                for attempt in range(3):
                    await guard()
                    try:
                        _, data = await next_resource(url, "SEGMENT", period=period)
                        break
                    except MediaStalled:
                        raise
                    except (ConnectionError, TimeoutError) as exc:
                        if rescue or attempt == 2:
                            raise
                        remaining = progress.remaining(loop.time())
                        reason = (
                            str(exc)
                            if isinstance(exc, HlsNetworkFailure)
                            else "TIMEOUT"
                            if isinstance(exc, TimeoutError)
                            else "NETWORK"
                        )
                        rescue = reason == "HLS_FIRST_BYTE_TIMEOUT"
                        if rescue:
                            # 出口已释放旧请求。立即串行重读同一序号，不为故障续期。
                            if self.warn and not progress.warned:
                                progress.warn(self.warn)
                        else:
                            await asyncio.sleep(min(0.25 * (2**attempt), remaining))
                        progress.segment_retries += 1
                        progress.segment_retry_reason = reason
                if initial_format == "mpegts" and (
                    len(data) % 188 or data[::188] != b"G" * (len(data) // 188)
                ):
                    raise ValueError("HLS TS 分片不完整")
                # 下载可能耗时，完整资源交给录制前再次确认同场及授权仍有效。
                await guard()
                yield data
                if sequence == self.first_sequence:
                    self.first_discontinuity = sequence in playlist.discontinuities
                next_sequence = sequence + 1
                self.next_sequence = next_sequence
                if duration is None:
                    self._media_seconds = None
                elif self._media_seconds is not None:
                    self._media_seconds += Decimal(str(duration))
                arrived = loop.time()
                if received:
                    progress.gaps.append(arrived - progress.last_media)
                warned = progress.warned
                progress.start(arrived, period or playlist.target)
                received = True
                if warned and self.recovered is not None:
                    # 先让上层写入并推进续接边界；预取收尾失败也不能丢失新片。
                    await self.recovered()
            if playlist.ended:
                # 读到标签并不表示已收齐分片。仅在清单正常耗尽时记录，不能
                # 据此推断直播间 OFFLINE，也不能跨运行继承上一次结束状态。
                self._endlist_consumed = True
                return
            progress.phase = "PLAYLIST_UNCHANGED" if progress.repeats else "PLAYLIST"
            now = loop.time()
            remaining = progress.remaining(now)
            refresh_at = now + min(remaining, max(0.5, min(3.0, playlist.target / 2)))
            if now < progress.early_at < refresh_at and self.standby_ready:
                refresh_at = progress.early_at
            if self.warn and not progress.warned and progress.warning_at < refresh_at:
                await asyncio.sleep(max(0.0, progress.warning_at - now))
                progress.warn(self.warn)
            await asyncio.sleep(max(0.0, refresh_at - loop.time()))
            if (
                progress.early_at < progress.deadline
                and loop.time() >= progress.early_at
                and self.standby_ready
                and self.standby_ready()
            ):
                progress.deadline = loop.time()
                raise MediaStalled("HLS_MEDIA_STALLED")
            for attempt in range(3):
                await guard()
                try:
                    final, data = await next_resource(self.url, "PLAYLIST")
                    break
                except MediaStalled:
                    raise
                except (ConnectionError, TimeoutError):
                    if attempt == 2:
                        raise
                    await asyncio.sleep(min(0.25 * (2**attempt), progress.remaining(loop.time())))
            parsed = parse_playlist(data, final, self.platform)
            if not isinstance(parsed, MediaPlaylist):
                raise ValueError("HLS 媒体清单变为主清单")
            if parsed.sequence + len(parsed.urls) <= next_sequence:
                progress.repeats += 1
            self.url, playlist = final, parsed
