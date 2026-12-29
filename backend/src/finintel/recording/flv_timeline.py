"""只在 FFmpeg 派生输入中修整 FLV 时间戳与已证实的重播，不改写持久原件。"""

from collections import deque
from heapq import heappop, heappush

from .flv_continuity import FlvContinuityError, timestamp, with_timestamp

HEADER_SIZE = 13
MAX_TAG_SIZE = 4 * 1024**2
MAX_ADJUST_MS = 40
MAX_KEYFRAME_REWIND_MS = 1000
MAX_ANCHORED_REWIND_MS = 2000
MAX_REPLAY_TAGS = 256
MAX_LONG_REPLAY_MS = 5000
MAX_LONG_REPLAY_TAGS = 512
MAX_REPLAY_BYTES = 4 * 1024**2


def _av_packet(tag: bytes) -> bool:
    """仅用带实际编码负载的 AVC / AAC 包作重播证据。"""
    if tag[0] == 9:
        return len(tag) > 20 and tag[11] in (0x17, 0x27) and tag[12] == 1
    return tag[0] == 8 and len(tag) > 17 and tag[11] >> 4 == 10 and tag[12] == 1


def _dual_track_suffix(
    history: deque[bytes], first: bytes, *, anchor_only: bool, long_replay: bool = False
) -> tuple[bytes, ...]:
    # 只匹配唯一的原始关键帧和一直到当前末尾的完整后缀。不能只比较
    # 已修整的时间戳或单轨摘要，同一时刻的不同码流必须分别保留。
    starts = [i for i, item in enumerate(history) if item == first]
    if len(starts) != 1:
        return ()
    suffix = tuple(history)[starts[0] :]
    if not long_replay and len(suffix) > MAX_REPLAY_TAGS:
        return ()
    last = {8: -1, 9: -1}
    counts = {8: 0, 9: 0}
    start = timestamp(first)
    first_audio: int | None = None
    limit = MAX_ANCHORED_REWIND_MS if anchor_only else MAX_KEYFRAME_REWIND_MS
    if long_replay:
        limit = MAX_LONG_REPLAY_MS
    for i, item in enumerate(suffix):
        track = item[0]
        stamp = timestamp(item)
        if stamp <= last[track] or not start <= stamp <= start + limit:
            return ()
        # 长回拨绝不只凭锚点重基。两轨必须从关键帧附近连续覆盖至末尾，
        # 音频超过一帧低采样率 AAC 的间隔、视频间隔过大时交独立核验。
        if long_replay and stamp - max(start, last[track]) > (64 if track == 8 else 250):
            return ()
        if track == 8 and first_audio is None:
            first_audio = stamp
        last[track] = stamp
        counts[track] += 1
        if anchor_only and min(counts.values()) >= 2 and first_audio is not None:
            # 较长回拨仅允许重基。找到两轨交叠、时间和编码负载均可比的
            # 最短前缀即可确认来源；后续可能出现不同内容，整段都要保留。
            previous_audio = next(timestamp(t) for t in reversed(suffix) if t[0] == 8)
            if not MAX_ADJUST_MS <= previous_audio - first_audio <= limit:
                return ()
            if first_audio < last[9]:
                return suffix[: i + 1]
    if min(counts.values()) < 2 or first_audio is None or first_audio >= last[9]:
        return ()
    if long_replay and abs(last[9] - last[8]) > 100:
        return ()
    return suffix


class FlvTimeline:
    """跨任意磁盘块边界解析标签；原件观测和派生处理互不影响。"""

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
        self.duplicate_groups = 0
        self.duplicate_tags = 0
        self._history: deque[bytes] = deque()
        self._history_size = 0
        self._candidate: tuple[bytes, ...] = ()
        self._matched = 0
        self._anchor_only = False
        self._long_replay = False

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
            if self.repair:
                self._derive(tag, output)
            else:
                self._tag(tag)
            offset = end
        del self.buffer[:offset]
        return bytes(output)

    def _confirmed_eof_replay(self) -> bool:
        """完整 EOF 才核对长重传。未重传的尾包已随原组输出，绝不裁掉原组。"""
        if not self._candidate or not self._long_replay or self.buffer:
            return False
        matched = self._candidate[: self._matched]
        remaining = self._candidate[self._matched :]
        videos = [tag for tag in remaining if tag[0] == 9]
        if not videos:
            # 保留原有完整匹配至最后一帧画面、原组仅多短尾音的规则。
            return matched[-1][0] == 9 and timestamp(remaining[-1]) - timestamp(matched[-1]) <= 100
        if len(videos) != 1 or videos[0][11] != 0x27:
            return False
        # _dual_track_suffix 已核对 AVC/AAC 编码和逐轨严格递增。只允许
        # 原组多一个非关键帧，且每轨都必须有足够的相同包来证明末端位置。
        ends = {}
        for track in (8, 9):
            stamps = [timestamp(tag) for tag in matched if tag[0] == track]
            if len(stamps) < 2:
                return False
            ends[track] = stamps[-1]
            if any(tag[0] == track and timestamp(tag) - stamps[-1] > 100 for tag in remaining):
                return False
        # 匹配段必须已含覆盖最后一帧匹配画面的音频。提前断在视频包上
        # 不能单凭剩余包较少放行。
        return 0 <= ends[8] - ends[9] <= 100

    def finish(self) -> bytes:
        if self._confirmed_eof_replay():
            self._consume_duplicate()
            return b""
        output = bytearray()
        self._flush_candidate(output)
        return bytes(output)

    def _consume_duplicate(self) -> None:
        self.duplicate_groups += 1
        self.duplicate_tags += self._matched
        self._candidate = ()
        self._matched = 0
        self.metadata_boundary = False

    def _flush_candidate(self, output: bytearray) -> None:
        for item in self._candidate[: self._matched]:
            self._emit(item, output)
        self._candidate = ()
        self._matched = 0

    def _rebase(self, first_dts: int) -> None:
        assert self.derived_end is not None
        self.epoch_offset = self.derived_end + 1 - first_dts
        self.rebased_epochs += 1
        self._history.clear()
        self._history_size = 0

    def _derive(self, tag: bytes, output: bytearray) -> None:
        if self._candidate:
            if tag == self._candidate[self._matched]:
                self._matched += 1
                if self._matched == len(self._candidate):
                    if self._anchor_only:
                        self._rebase(timestamp(self._candidate[0]))
                        self._flush_candidate(output)
                        return
                    self._consume_duplicate()
                return
            self._flush_candidate(output)
        if (
            self.metadata_boundary
            and self.last_dts is not None
            and tag[0] == 9
            and _av_packet(tag)
            and tag[11] == 0x17
        ):
            rewind = self.last_dts - (timestamp(tag) + self.epoch_offset)
            if MAX_ADJUST_MS <= rewind <= MAX_LONG_REPLAY_MS:
                self._long_replay = rewind > MAX_ANCHORED_REWIND_MS
                self._anchor_only = MAX_KEYFRAME_REWIND_MS < rewind <= MAX_ANCHORED_REWIND_MS
                self._candidate = _dual_track_suffix(
                    self._history, tag, anchor_only=self._anchor_only, long_replay=self._long_replay
                )
                if self._candidate:
                    # 候选仅引用历史标签。完整匹配前不省略任何内容。
                    self._matched = 1
                    return
        self._emit(tag, output)

    def _emit(self, tag: bytes, output: bytearray) -> None:
        output.extend(self._tag(tag))
        if tag[0] == 18:
            return
        packet = _av_packet(tag)
        if not packet:
            # 不跨时间基或解码配置边界消除重播。
            self._history.clear()
            self._history_size = 0
        if packet:
            self._history.append(tag)
            self._history_size += len(tag)
            while (
                len(self._history) > MAX_LONG_REPLAY_TAGS or self._history_size > MAX_REPLAY_BYTES
            ):
                self._history_size -= len(self._history.popleft())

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
            and MAX_ADJUST_MS <= self.last_dts - mapped_dts <= MAX_KEYFRAME_REWIND_MS
        ):
            # 平台可在当前连接中再发脚本头及近期关键帧。源端短回拨后，
            # 无法确认双轨完全重播时，用同一个偏移接续两轨，保留全部内容。
            self._rebase(dts)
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
