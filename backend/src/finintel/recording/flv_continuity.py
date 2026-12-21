"""同一录制进程中把重新建立的 FLV 上游接回单调时间轴。"""

from dataclasses import dataclass, field


class FlvContinuityError(ValueError):
    """无法在不猜测媒体内容的前提下继续同一条 FLV 管道。"""


class FlvConfigurationChanged(FlvContinuityError):
    """新连接需要独立解码上下文，仅暴露变化的轨道。"""

    def __init__(self, track: str):
        super().__init__("FLV 解码配置变化")
        self.track = track


class FlvClockRegression(FlvContinuityError):
    def __init__(self, track: str):
        super().__init__("FLV 重连续接时同轨时间戳回退")
        self.track = track


def timestamp(tag: bytes) -> int:
    return int.from_bytes(tag[7:8] + tag[4:7])


def with_timestamp(tag: bytes, value: int) -> bytes:
    if not 0 <= value <= 0xFFFFFFFF:
        raise FlvContinuityError("FLV 时间戳溢出")
    return tag[:4] + (value & 0xFFFFFF).to_bytes(3, "big") + bytes([value >> 24]) + tag[8:]


def _kind(tag: bytes) -> tuple[str, bool]:
    """返回轨道和是否为解码配置；脚本、空包及结束标记没有媒体时钟。"""
    if len(tag) < 15:
        raise FlvContinuityError("FLV 标签过短")
    size = int.from_bytes(tag[1:4])
    if len(tag) != 11 + size + 4 or int.from_bytes(tag[-4:]) != size + 11:
        raise FlvContinuityError("FLV 标签长度无效")
    if tag[0] == 18:
        return "", False
    if tag[0] not in (8, 9):
        raise FlvContinuityError("FLV 标签类型无效")
    track = "audio" if tag[0] == 8 else "video"
    # FLV 的 AAC/AVC Sequence Header 是连接建立的解码配置，不是媒体帧。
    configured = size >= 2 and tag[12] == 0
    if not configured and (size <= (5 if tag[0] == 9 else 2) or tag[12] != 1):
        return "", False
    return track, configured


def media_track(tag: bytes) -> str:
    track, configured = _kind(tag)
    return track if not configured else ""


@dataclass(slots=True)
class FlvContinuity:
    """首连接原样透传；后续连接只拼接已确认同配置的媒体标签。

    以相邻连接末包、首包收到时的单调时钟间隔估算暂停时长。两轨共用同一
    平移量，媒体标签正文、长度和编码数据不改写。
    """

    configurations: dict[str, set[bytes]] = field(default_factory=dict)
    last_by_track: dict[str, int] = field(default_factory=dict)
    max_timestamp: int | None = None
    last_arrival: float | None = None
    resumed: bool = False
    target_start: int | None = None
    original_start: int | None = None
    inserted_gap_ms: int = 0

    def begin(self, *, resumed: bool, now: float) -> int:
        self.resumed = resumed
        self.target_start = None
        self.original_start = None
        self.inserted_gap_ms = 0
        if not resumed:
            return 0
        # 此时只知道连接已打开。等首个完整媒体标签到达后再确定最终偏移。
        self._place_start(now)
        return self.inserted_gap_ms

    def _place_start(self, now: float) -> None:
        if self.max_timestamp is None or self.last_arrival is None:
            raise FlvContinuityError("首连接缺少可续接媒体")
        elapsed = max(0, round((now - self.last_arrival) * 1000))
        # 同一时间戳在 FFmpeg 中会形成重复 DTS。网络几乎瞬间恢复时也至少
        # 前移 1 毫秒；较长断流按本机单调时钟保留为真实缺口。
        self.inserted_gap_ms = max(1, elapsed)
        self.target_start = self.max_timestamp + self.inserted_gap_ms
        if self.target_start > 0xFFFFFFFF:
            raise FlvContinuityError("FLV 时间戳溢出")

    def accept(self, tag: bytes, *, now: float) -> bytes | None:
        track, configured = _kind(tag)
        if not track:
            # 只略过重连首帧前的头部。后续脚本标记仍可供派生时间轴识别回拨。
            return None if self.resumed and self.original_start is None else tag
        if configured:
            body = tag[11:]
            if not self.resumed:
                # FLV 封装端可能先发一个仅含标签头的 AAC Sequence Header，
                # 随后再发携带 AudioSpecificConfig 的完整版本。记录首连接
                # 实际接受过的全部配置，重连只省略这些已知版本。
                self.configurations.setdefault(track, set()).add(body)
                return tag
            if body not in self.configurations.get(track, set()):
                raise FlvConfigurationChanged(track)
            return None
        if not self.resumed:
            self.last_arrival = now
            stamp = timestamp(tag)
            self.last_by_track[track] = stamp
            self.max_timestamp = (
                stamp if self.max_timestamp is None else max(self.max_timestamp, stamp)
            )
            return tag
        stamp = timestamp(tag)
        if self.original_start is None:
            # CDN 常以 0 为配置时间而媒体从本场的绝对 DTS 开始，二者不可相减。
            self._place_start(now)
            self.original_start = stamp
        assert self.target_start is not None
        mapped = self.target_start + stamp - self.original_start
        if track in self.last_by_track and mapped <= self.last_by_track[track]:
            raise FlvClockRegression(track)
        if mapped < 0 or mapped > 0xFFFFFFFF:
            raise FlvContinuityError("FLV 重连时间戳无效")
        assert self.max_timestamp is not None
        self.last_by_track[track] = mapped
        self.max_timestamp = max(self.max_timestamp, mapped)
        self.last_arrival = now
        return with_timestamp(tag, mapped)
