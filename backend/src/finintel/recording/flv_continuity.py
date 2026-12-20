"""同一录制进程中把重新建立的 FLV 上游接回单调时间轴。"""

from dataclasses import dataclass, field


class FlvContinuityError(ValueError):
    """无法在不猜测媒体内容的前提下继续同一条 FLV 管道。"""


def timestamp(tag: bytes) -> int:
    return int.from_bytes(tag[7:8] + tag[4:7])


def with_timestamp(tag: bytes, value: int) -> bytes:
    if not 0 <= value <= 0xFFFFFFFF:
        raise FlvContinuityError("FLV 时间戳溢出")
    return tag[:4] + (value & 0xFFFFFF).to_bytes(3, "big") + bytes([value >> 24]) + tag[8:]


def _kind(tag: bytes) -> tuple[str, bool]:
    """返回轨道和是否为解码配置；脚本标签返回空轨道。"""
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
    return track, configured


def media_track(tag: bytes) -> str:
    track, configured = _kind(tag)
    return track if not configured else ""


@dataclass(slots=True)
class FlvContinuity:
    """首连接原样透传；后续连接只拼接已确认同配置的媒体标签。

    ``last_arrival`` 与重连开始时刻都来自同一单调时钟，二者差值作为真实
    断流跨度写入新标签时间戳。媒体标签正文、长度和编码数据不改写。
    """

    configurations: dict[str, set[bytes]] = field(default_factory=dict)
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
        if self.max_timestamp is None or self.last_arrival is None:
            raise FlvContinuityError("首连接缺少可续接媒体")
        elapsed = max(0, round((now - self.last_arrival) * 1000))
        # 同一时间戳在 FFmpeg 中会形成重复 DTS。网络几乎瞬间恢复时也至少
        # 前移 1 毫秒；较长断流按本机单调时钟保留为真实缺口。
        self.inserted_gap_ms = max(1, elapsed)
        self.target_start = self.max_timestamp + self.inserted_gap_ms
        if self.target_start > 0xFFFFFFFF:
            raise FlvContinuityError("FLV 时间戳溢出")
        return self.inserted_gap_ms

    def accept(self, tag: bytes, *, now: float) -> bytes | None:
        track, configured = _kind(tag)
        if not track:
            # 首连接的脚本元数据完整保留；重连后的脚本头只会重置解析器状态。
            return None if self.resumed else tag
        if not configured or self.last_arrival is None:
            self.last_arrival = now
        body = tag[11:]
        if not self.resumed:
            if configured:
                # FLV 封装端可能先发一个仅含标签头的 AAC Sequence Header，
                # 随后再发携带 AudioSpecificConfig 的完整版本。记录首连接
                # 实际接受过的全部配置，重连只省略这些已知版本。
                self.configurations.setdefault(track, set()).add(body)
            stamp = timestamp(tag)
            self.max_timestamp = (
                stamp if self.max_timestamp is None else max(self.max_timestamp, stamp)
            )
            return tag
        if configured:
            # 重试连接都收到新 Sequence Header。相同配置直接省略，已有 FFmpeg
            # 解码上下文继续使用；配置变化无法静默拼成同一轨，交给上层新开录制。
            if body not in self.configurations.get(track, set()):
                raise FlvContinuityError("FLV 解码配置变化")
            if self.original_start is None:
                self.original_start = timestamp(tag)
            return None
        stamp = timestamp(tag)
        if self.original_start is None:
            self.original_start = stamp
        assert self.target_start is not None
        mapped = self.target_start + stamp - self.original_start
        if mapped < 0 or mapped > 0xFFFFFFFF:
            raise FlvContinuityError("FLV 重连时间戳无效")
        assert self.max_timestamp is not None
        self.max_timestamp = max(self.max_timestamp, mapped)
        return with_timestamp(tag, mapped)
