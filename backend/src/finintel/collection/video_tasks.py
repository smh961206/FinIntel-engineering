"""M2-01 两平台采集共用的任务输入和回执检查，不负责媒体下载或下游复用。"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class VideoMediaInput:
    """按内部单元与完整媒体区分。首次发现可无指纹，禁止用音频或标题代替。"""

    unit_id: UUID
    media_sha256: str | None
    stage_contract: str
    config_signature: str


@dataclass(frozen=True, slots=True)
class VideoTaskReceipt:
    """从已登记的业务任务读取实际输入，不得用本次请求原样回填。"""

    task_id: UUID
    key: VideoMediaInput


async def ensure_video_tasks(
    register: Callable[[VideoMediaInput], Awaitable[VideoTaskReceipt | None]],
    inputs: Iterable[VideoMediaInput],
) -> None:
    """在采集短事务中逐笔核对。错单、缺单或不同输入共用一次回执时停止提交。"""
    receipts: set[UUID] = set()
    for key in inputs:
        receipt = await register(key)
        if (
            receipt is None
            or receipt.key != key
            or not receipt.task_id.int
            or receipt.task_id in receipts
        ):
            raise RuntimeError("视频业务任务回执缺失或冲突")
        receipts.add(receipt.task_id)
