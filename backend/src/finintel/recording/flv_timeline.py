"""只在 FFmpeg 派生输入中修整重合的 FLV AVC 包时间，不改写持久原件。"""

from heapq import heappop, heappush

from .flv_continuity import FlvContinuityError, timestamp, with_timestamp

HEADER_SIZE = 13
MAX_TAG_SIZE = 4 * 1024**2
MAX_ADJUST_MS = 40
MAX_KEYFRAME_REWIND_MS = 1000


class FlvTimeline:
    """跨任意磁盘块边界解析标签，保留全部编码负载与真实大的时间间隔。"""

    def __init__(self, *, repair: bool) -> None:
        self.repair = repair
        self.buffer = bytearray()
        self.header = False
        self.last_dts: int | None = None
        # PTS 可因 B 帧重排而前后变化；只清除早于最新 DTS、不会再出现的 PTS。
        self.used_pts: set[int] = set()
        self.expiry: list[int] = []
        self.first_media: int | None = None
        self.media_tags = 0
        self.media_end: int | None = None
        self.adjusted = 0
        self.epoch_offset = 0
        self.derived_end: int | None = None
        self.metadata_boundary = False
        self.rebased_epochs = 0

    @property
    def elapsed_ms(self) -> int | None:
        if self.first_media is None or self.media_end is None:
            return None
        return self.media_end - self.first_media

    def feed(self, chunk: bytes) -> bytes:
        self.buffer.extend(chunk)
        output = bytearray()
        offset = 0
        if not self.header:
            if len(self.buffer) < HEADER_SIZE:
                return b""
            if self.buffer[:3] != b"FLV" or self.buffer[5:9] != b"\0\0\0\x09":
                raise FlvContinuityError("派生输入 FLV 头无效")
            if self.repair:
                output.extend(self.buffer[:HEADER_SIZE])
            offset = HEADER_SIZE
            self.header = True
        while len(self.buffer) - offset >= 11:
            size = int.from_bytes(self.buffer[offset + 1 : offset + 4])
            if size > MAX_TAG_SIZE:
                raise FlvContinuityError("派生输入 FLV 标签过大")
            end = offset + 15 + size
            if end > len(self.buffer):
                break
            tag = bytes(self.buffer[offset:end])
            if int.from_bytes(tag[-4:]) != size + 11:
                raise FlvContinuityError("派生输入 FLV 标签长度无效")
            normalized = self._tag(tag)
            if self.repair:
                output.extend(normalized)
            offset = end
        del self.buffer[:offset]
        return bytes(output)

    def _tag(self, tag: bytes) -> bytes:
        size = len(tag) - 15
        dts = timestamp(tag)
        avc = tag[0] == 9 and size >= 5 and tag[11] & 15 == 7 and tag[12] == 1
        if not avc and not (tag[0] == 8 and size >= 2 and tag[12] == 1):
            if self.repair and tag[0] == 18:
                self.metadata_boundary = self.last_dts is not None
            return tag
        self.media_tags += 1
        pts = dts + int.from_bytes(tag[13:16], signed=True) if avc else dts
        if self.first_media is None:
            self.first_media = min(dts, pts)
        self.media_end = max(self.media_end or 0, dts, pts)
        if not self.repair:
            return tag
        mapped_dts = dts + self.epoch_offset
        if (
            self.metadata_boundary
            and avc
            and tag[11] >> 4 == 1
            and self.last_dts is not None
            and self.derived_end is not None
            and MAX_ADJUST_MS < self.last_dts - mapped_dts <= MAX_KEYFRAME_REWIND_MS
        ):
            # 平台可在当前连接中再发脚本头及近期关键帧。源端短回拨后，
            # 用同一个偏移接续两轨，保留实际收到的重复内容与原始时间。
            self.epoch_offset += self.derived_end + 1 - mapped_dts
            self.rebased_epochs += 1
        self.metadata_boundary = False
        mapped_dts = dts + self.epoch_offset
        mapped_pts = pts + self.epoch_offset
        if not avc:
            self.derived_end = max(self.derived_end or 0, mapped_dts)
            if self.epoch_offset:
                self.adjusted += 1
                return with_timestamp(tag, mapped_dts)
            return tag
        new_dts = max(mapped_dts, self.last_dts + 1) if self.last_dts is not None else mapped_dts
        new_pts = max(mapped_pts, new_dts)
        while self.expiry and self.expiry[0] < new_dts:
            self.used_pts.remove(heappop(self.expiry))
        while new_pts in self.used_pts:
            new_pts += 1
        if max(new_dts - mapped_dts, new_pts - mapped_pts) > MAX_ADJUST_MS:
            # 大幅倒序或时间戳重置须保留为异常，不能压缩真实时间轴。
            raise FlvContinuityError("派生输入时间戳修整超限")
        self.last_dts = new_dts
        self.derived_end = max(self.derived_end or 0, new_dts, new_pts)
        self.used_pts.add(new_pts)
        heappush(self.expiry, new_pts)
        if (new_dts, new_pts) == (dts, pts):
            return tag
        self.adjusted += 1
        tag = with_timestamp(tag, new_dts)
        return tag[:13] + (new_pts - new_dts).to_bytes(3, "big", signed=True) + tag[16:]
