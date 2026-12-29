"""D09-03/04 离线重放单轮已封口 TS。收件时钟与媒体位置分离，不生成录制清单。"""

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Literal
from uuid import UUID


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


def resume_trial(
    pieces: Sequence[ClosedPiece],
    digests: Sequence[str],
    *,
    session: UUID,
    run: UUID,
    fence: int,
    until_ms: int,
    final: bool = False,
    steady_wait_ms: int = 24_000,
    previous: tuple[bytes, str] | None = None,
) -> tuple[bytes, tuple[Batch, ...]]:
    """重放实验的完整封口前缀，返回候选记录与新增分批。只接受已确认记录及其独立摘要。

    这里的时间始终相对于同一次录制的起点。分批记录不证明 ASR 已派发、完成或结算。
    """
    if (
        not session.int
        or not run.int
        or type(fence) is not int
        or fence <= 0
        or type(until_ms) is not int
        or type(final) is not bool
        or len(pieces) != len(digests)
        or any(not re.fullmatch("[0-9a-f]{64}", digest) for digest in digests)
        or any(
            type(value) is not int for p in pieces for value in (p.start_ms, p.end_ms, p.closed_ms)
        )
    ):
        raise ValueError("实验来源、片摘要或相对时钟无效")

    def freeze(count: int, at: int, ended: bool, wait: int) -> tuple[bytes, list[Batch]]:
        plan = replay(pieces[:count], until_ms=at, final=ended, steady_wait_ms=wait)
        data = {
            "schema": "audio-batch-trial.v1",
            "session": str(session),
            "run": str(run),
            "fence": fence,
            "until_ms": at,
            "final": ended,
            "steady_wait_ms": wait,
            "pieces": [
                {**asdict(p), "sha256": digest}
                for p, digest in zip(pieces[:count], digests[:count], strict=True)
            ],
            "batches": [asdict(b) for b in plan],
        }
        return json.dumps(data, sort_keys=True, separators=(",", ":")).encode(), plan

    frozen: list[Batch] = []
    if previous is not None:
        raw, digest = previous
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("实验记录摘要不符")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema") != "audio-batch-trial.v1":
            raise ValueError("非本版实验记录，不重分既有清单")
        at, ended, wait = data.get("until_ms"), data.get("final"), data.get("steady_wait_ms")
        saved = data.get("pieces")
        if (
            type(at) is not int
            or type(ended) is not bool
            or type(wait) is not int
            or not isinstance(saved, list)
            or len(saved) > len(pieces)
            or at > until_ms
            or (ended and (not final or at != until_ms or len(saved) != len(pieces)))
            or (len(saved) < len(pieces) and pieces[len(saved)].closed_ms < at)
        ):
            raise ValueError("实验记录截断、重开或时钟倒退")
        expected, frozen = freeze(len(saved), at, ended, wait)
        if expected != raw:
            raise ValueError("实验来源或已冻结批次不一致")
        steady_wait_ms = wait
    if type(steady_wait_ms) is not int:
        raise ValueError("实验等待时间无效")
    record, batches = freeze(len(pieces), until_ms, final, steady_wait_ms)
    if batches[: len(frozen)] != frozen:
        raise ValueError("补投改变已冻结批次")
    return record, tuple(batches[len(frozen) :])
