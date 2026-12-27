"""M1-02 已关闭原件的只读派生诊断。位置按拼接后的原件计，字节从 0、标签从 1 开始。"""

import os
import stat
from pathlib import Path

from finintel.recording.flv_continuity import FlvContinuityError, timestamp
from finintel.recording.flv_timeline import HEADER_SIZE, FlvTimeline
from finintel.recording.input_journal import READ_SIZE, InputEvidence, verify_input

_REASONS = {
    "派生输入 FLV 头无效": "INVALID_HEADER",
    "派生输入 FLV 标签过大": "TAG_TOO_LARGE",
    "派生输入 FLV 标签长度无效": "INVALID_TAG_LENGTH",
    "派生输入时间戳修整超限": "ADJUST_LIMIT",
    "FLV 时间戳溢出": "TIMESTAMP_OVERFLOW",
}


class _Trace(FlvTimeline):
    """只观察生产解析器分出的标签，不改变修整、缓存或重播策略。"""

    def __init__(self) -> None:
        super().__init__(repair=True)
        self.offset = HEADER_SIZE
        self.tag_no = 1
        self.candidate_start: dict[str, int] | None = None
        self.detail: dict[str, object] = {}

    def _derive(self, tag: bytes, output: bytearray) -> None:
        super()._derive(tag, output)
        if self._matched == 1:
            self.candidate_start = {"tag_no": self.tag_no, "offset": self.offset}
        elif not self._matched:
            self.candidate_start = None
        self.offset += len(tag)
        self.tag_no += 1

    def _tag(self, tag: bytes) -> bytes:
        previous, boundary = self.last_dts, self.metadata_boundary
        try:
            return super()._tag(tag)
        except FlvContinuityError as exc:
            # 候选失配、完成匹配或 EOF 都可能在回放已缓冲的标签时失败。
            if self._candidate and self.candidate_start:
                start = self.candidate_start
                offset = start["offset"]
                for index, item in enumerate(self._candidate[: self._matched]):
                    if item is tag:
                        self.detail.update(
                            candidate_start=start, tag_no=start["tag_no"] + index, offset=offset
                        )
                        break
                    offset += len(item)
            video = tag[0] == 9
            dts = timestamp(tag)
            pts = dts + int.from_bytes(tag[13:16], signed=True) if video else dts
            self.detail.update(
                track="video" if video else "audio",
                keyframe=video and tag[11] >> 4 == 1,
                has_payload=len(tag) > (20 if video else 17),
                dts_ms=dts,
                pts_ms=pts,
                previous_video_dts_ms=previous,
                metadata_boundary=boundary,
                epoch_offset_ms=self.epoch_offset,
            )
            if _REASONS.get(str(exc)) == "ADJUST_LIMIT":
                # 只在生产代码已拒绝后复算偏差。此前已移除过期 PTS，尚未写入本帧。
                mapped_dts = dts + self.epoch_offset
                mapped_pts = pts + self.epoch_offset
                target = max(mapped_dts, previous + 1) if previous is not None else mapped_dts
                display = max(mapped_pts, target)
                while display in self.used_pts:
                    display += 1
                self.detail.update(
                    dts_adjust_ms=target - mapped_dts, pts_adjust_ms=display - mapped_pts
                )
            raise


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def inspect_timeline(
    folder: Path, *, run: str, session: str, fence: int, evidence: InputEvidence
) -> dict[str, object]:
    """仅验证 FLV 派生时间轴。OK 不代表双轨可解码、封存完整或验收通过。"""
    if evidence.media_format != "flv":
        return {"status": "UNSUPPORTED_FORMAT"}
    try:
        evidence = InputEvidence.from_metadata(evidence.metadata())
        paths = ((folder / evidence.name).with_suffix(".json"), *evidence.paths(folder))
        before = tuple(_stamp(p.lstat()) for p in paths)
        verify_input(folder, run=run, session=session, fence=fence, evidence=evidence)
        if before != tuple(_stamp(p.lstat()) for p in paths):
            return {"status": "INVALID_EVIDENCE"}
        result = _scan(paths[1:], before[1:], evidence.size)
        if before != tuple(_stamp(p.lstat()) for p in paths):
            return {"status": "INVALID_EVIDENCE"}
        return result
    except (OSError, ValueError, TypeError, RecursionError):
        return {"status": "INVALID_EVIDENCE"}


def _scan(
    parts: tuple[Path, ...], before: tuple[tuple[int, ...], ...], size: int
) -> dict[str, object]:
    trace = _Trace()
    finished = False
    try:
        for part, expected in zip(parts, before, strict=True):
            with part.open("rb") as stream:
                if _stamp(os.fstat(stream.fileno())) != expected:
                    return {"status": "INVALID_EVIDENCE"}
                while chunk := stream.read(READ_SIZE):
                    trace.feed(chunk)
        finished = True
        trace.finish()
    except FlvContinuityError as exc:
        stage = "finish" if finished else "feed" if trace.header else "header"
        trigger = {
            "tag_no": trace.tag_no if stage == "feed" else None,
            "offset": size if finished else trace.offset if trace.header else 0,
        }
        return {
            "status": "REJECTED",
            "stage": stage,
            "reason": _REASONS.get(str(exc), "OTHER"),
            "trigger": trigger,
            "candidate_start": None,
            **trigger,
            **trace.detail,
        }
    except OSError:
        return {"status": "READ_ERROR"}

    if not trace.header or trace.buffer:
        return {
            "status": "TRUNCATED",
            "offset": trace.offset if trace.header else 0,
            "tag_no": trace.tag_no if trace.header else None,
            "trailing_bytes": len(trace.buffer),
        }
    return {
        "status": "OK",
        "tags": trace.tag_no - 1,
        "adjusted_tags": trace.adjusted,
        "rebased_epochs": trace.rebased_epochs,
        "duplicate_tags": trace.duplicate_tags,
    }
