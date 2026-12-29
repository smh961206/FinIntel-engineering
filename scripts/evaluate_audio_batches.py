"""D09-03/04 离线重放单轮已封口 TS。收件时钟与媒体位置分离，不生成录制清单。"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ClosedPiece:
    start_ms: int
    end_ms: int
    closed_ms: int  # 取得关闭证明时的相对单调时钟


@dataclass(frozen=True)
class Batch:
    first: int
    stop: int
    ready_ms: int
    reason: Literal["首批", "满批", "超时", "断点", "尾批"]
    context_from: int | None  # 仅相邻批可沿用上文，不能重送前批音频


def replay(
    pieces: Iterable[ClosedPiece],
    *,
    until_ms: int,
    final: bool = False,
    steady_wait_ms: int = 24_000,
) -> list[Batch]:
    """模拟封口、定时唤醒和最终清单事件。未来未封口的片不能用于决策。"""
    if steady_wait_ms <= 0:
        raise ValueError("续批等待必须为正")
    if until_ms < 0:
        raise ValueError("无效的观察时间")
    result: list[Batch] = []
    first = count = 0
    previous: ClosedPiece | None = None
    context: int | None = None
    deadline = 0

    def emit(at: int, reason: Literal["首批", "满批", "超时", "断点", "尾批"]) -> None:
        nonlocal first, context
        result.append(Batch(first, count, at, reason, context))
        context = len(result) - 1
        first = count

    for piece in pieces:
        if not 0 <= piece.start_ms < piece.end_ms or not 0 <= piece.closed_ms <= until_ms:
            raise ValueError("无效的已封口片")
        if previous and (piece.start_ms < previous.end_ms or piece.closed_ms < previous.closed_ms):
            raise ValueError("媒体重叠或收件时钟倒退")
        # 到点先发已有片，保证先触发定时器与同刻收到下一片的边界一致。
        if count > first and deadline <= piece.closed_ms:
            emit(deadline, "超时")
        if previous and previous.end_ms != piece.start_ms:
            if count > first:
                emit(piece.closed_ms, "断点")
            context = None
        if count == first:
            deadline = piece.closed_ms + (12_000 if not result else steady_wait_ms)
        previous = piece
        count += 1
        if not result and count == 2:
            emit(piece.closed_ms, "首批")
        elif count - first == 5:
            emit(piece.closed_ms, "满批")
    if count > first:
        if deadline <= until_ms:
            emit(deadline, "超时")
        elif final:
            emit(until_ms, "尾批")
    return result
