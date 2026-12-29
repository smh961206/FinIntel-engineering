"""只观察录制媒体目录所在文件系统，不操作录像、任务或保留策略。"""

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from finintel.notice_live import LiveAssessment
from finintel.notices import Signal

GIB = 1024**3
PRESSURE = "storage:media:pressure:"
UNKNOWN = "storage:media:unknown"


@dataclass(frozen=True)
class Space:
    total: int
    used: int
    free: int


def _sample(root: Path) -> Space | None:
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return None
    if usage.total <= 0 or not 0 <= usage.used <= usage.total or not 0 <= usage.free <= usage.total:
        return None
    return Space(usage.total, usage.used, usage.free)


class MediaSpaceProbe:
    """挂载无响应时至多留一个在途查询。迟到结果不能解除新一轮告警。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.pending: asyncio.Task[Space | None] | None = None

    async def read(self, *, wait_seconds: float = 1) -> Space | None:
        if self.pending is not None and not self.pending.done():
            return None
        self.pending = asyncio.create_task(asyncio.to_thread(_sample, self.root))
        done, _ = await asyncio.wait([self.pending], timeout=wait_seconds)
        return self.pending.result() if done else None


def space_pressure(space: Space) -> Literal["normal", "warning", "critical"]:
    if space.used * 100 >= space.total * 90 or space.free <= 5 * GIB:
        return "critical"
    if space.used * 100 >= space.total * 80 or space.free <= 10 * GIB:
        return "warning"
    return "normal"


def storage_signals(space: Space | None, assessment: LiveAssessment) -> list[Signal]:
    if space is None:
        assessment.unverified_prefixes += (PRESSURE,)
        return [
            Signal(
                key=UNKNOWN,
                reason="MEDIA_SPACE_UNKNOWN",
                severity="warning",
                title="无法核实录制盘空间",
                body="请检查媒体目录挂载及可用空间。原有空间警报仍保留。",
                target="system",
            )
        ]
    assessment.resolutions[UNKNOWN] = "已重新取得录制盘容量。"
    pressure = space_pressure(space)
    critical = pressure == "critical"
    if pressure == "normal":
        for level in ("warning", "critical"):
            assessment.resolutions[PRESSURE + level] = "录制盘使用率低于 80%，可用空间超过 10 GiB。"
        return []
    # 升级为紧急时独立产生未读通知。相同级别不因每次写入而反复提醒。
    if critical:
        assessment.resolutions[PRESSURE + "warning"] = "空间压力已升级为紧急，请查看新提醒。"
    else:
        assessment.resolutions[PRESSURE + "critical"] = "空间压力已降低，仍达到预警条件。"
    return [
        Signal(
            key=PRESSURE + ("critical" if critical else "warning"),
            reason="MEDIA_SPACE_CRITICAL" if critical else "MEDIA_SPACE_LOW",
            severity="critical" if critical else "warning",
            title="录制盘空间紧急" if critical else "录制盘空间预警",
            body=(
                f"触发时使用率 {space.used / space.total:.1%}，剩余 {space.free / GIB:.2f} GiB。"
                "请检查可用空间并及时扩容。此提醒不会停止录制或删除文件。"
            ),
            target="system",
        )
    ]
