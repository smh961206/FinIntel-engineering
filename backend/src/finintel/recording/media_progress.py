"""双平台实际媒体进度门禁；连接仍打开并不证明音视频连续到达。"""

MEDIA_IDLE_SECONDS = 8.0
TRACK_IDLE_SECONDS = 15.0


class MediaStalled(TimeoutError):
    """在有界时间内没有新的媒体帧或完整 HLS 分片。"""
