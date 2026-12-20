"""双平台实际媒体进度门禁；连接仍打开并不证明音视频连续到达。"""

from collections import deque

MEDIA_IDLE_SECONDS = 8.0
TRACK_IDLE_SECONDS = 15.0
MEDIA_WARNING_SECONDS = 2.0


class MediaProgress:
    """按最近真实媒体到达间隔调整 deadline，保留冷启动和抖动余量。"""

    def __init__(self, now: float, media_cap: float, track_cap: float):
        self.media_cap = media_cap
        self.track_cap = track_cap
        self.last = {"audio": now, "video": now}
        self.stamps: dict[str, int] = {}
        self.track_gaps = {track: deque[float](maxlen=64) for track in self.last}
        self.gaps: deque[float] = deque(maxlen=128)

    def observe(self, track: str, stamp: int, now: float) -> None:
        # 相同轨道重复的时间戳不是新的媒体进度；短回拨仍允许由时间轴核验处理。
        if self.stamps.get(track) == stamp:
            return
        if self.stamps:
            self.gaps.append(now - max(self.last.values()))
        if track in self.stamps:
            self.track_gaps[track].append(now - self.last[track])
        self.stamps[track] = stamp
        self.last[track] = now

    def deadline(self) -> float:
        idle = self.media_cap
        if len(self.gaps) >= 8:
            idle = min(self.media_cap, max(4.0, 3 * max(self.gaps)))
        deadlines = [max(self.last.values()) + idle]
        for track, last in self.last.items():
            gaps = self.track_gaps[track]
            budget = self.track_cap
            if len(gaps) >= 8:
                budget = min(self.track_cap, max(8.0, 3 * max(gaps)))
            deadlines.append(last + budget)
        return min(deadlines)

    def warning_at(self) -> float:
        # 短时故障提前取流；单轨失新也在其最终 deadline 之前预警。
        return min(
            max(self.last.values()) + min(MEDIA_WARNING_SECONDS, self.media_cap / 2),
            self.deadline() - min(MEDIA_WARNING_SECONDS, self.media_cap / 2),
        )


class MediaStalled(TimeoutError):
    """在有界时间内没有新的媒体帧或完整 HLS 分片。"""
