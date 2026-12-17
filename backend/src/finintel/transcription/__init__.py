"""单场直播的有序转写投影。由同一会话的串行发布者驱动。"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from .audio import AudioSegment as AudioSegment


def _utc(at: datetime) -> datetime:
    if at.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return at.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Revision:
    text: str
    at: datetime
    source: Literal["asr", "manual", "model"]
    reason: str
    request_id: str | None = None
    model: str | None = None
    prompt_version: str | None = None


@dataclass(frozen=True, slots=True)
class Row:
    segment: AudioSegment
    registered_at: datetime
    history: tuple[Revision, ...] = ()
    precision: Literal["SEGMENT"] = "SEGMENT"

    @property
    def text(self) -> str | None:
        return self.history[-1].text if self.history else None

    @property
    def version(self) -> int:
        return len(self.history)


@dataclass(frozen=True, slots=True)
class Snapshot:
    rows: tuple[Row, ...]
    watermark: int
    ready_count: int
    gaps: tuple[AudioSegment, ...]


class Transcript:
    def __init__(self, *, gap_wait: timedelta = timedelta(seconds=90)) -> None:
        if gap_wait < timedelta():
            raise ValueError("缺口等待时间不能为负")
        self._wait = gap_wait
        self._rows: dict[tuple[UUID, int], Row] = {}
        self._runs: set[UUID] = set()

    def register(self, segment: AudioSegment, *, at: datetime) -> None:
        at = _utc(at)
        key = segment.run_id, segment.seq
        if key in self._rows:
            self._get(segment)
            return
        if self._rows:
            previous = next(reversed(self._rows.values())).segment
            if segment.start_ms < previous.end_ms:
                raise ValueError("分片时间重叠或倒退")
            if segment.run_id == previous.run_id:
                if segment.seq != previous.seq + 1:
                    raise ValueError("分片序号不连续")
            elif segment.run_id in self._runs:
                raise ValueError("不能重新打开已结束的录制批次")
        if segment.run_id not in self._runs and segment.seq != 0:
            raise ValueError("新录制批次须从零开始")
        self._runs.add(segment.run_id)
        self._rows[key] = Row(segment, at)

    def _get(self, segment: AudioSegment) -> Row:
        row = self._rows.get((segment.run_id, segment.seq))
        if row is None or row.segment != segment:
            raise ValueError("分片未登记或输入已变化")
        return row

    def recognize(self, segment: AudioSegment, *, text: str, request_id: str, at: datetime) -> None:
        row = self._get(segment)
        at = _utc(at)
        if not request_id.strip():
            raise ValueError("缺少识别请求标识")
        if row.history:
            raw = row.history[0]
            if (raw.request_id, raw.text) == (request_id, text):
                return
            raise ValueError("原始识别不可覆盖")
        raw = Revision(text, at, "asr", "原始识别", request_id=request_id)
        self._rows[segment.run_id, segment.seq] = replace(row, history=(raw,))

    def correct(
        self,
        segment: AudioSegment,
        *,
        expected_version: int,
        text: str,
        reason: str,
        at: datetime,
        source: Literal["manual", "model"],
        model: str | None = None,
        prompt_version: str | None = None,
    ) -> None:
        row = self._get(segment)
        if not row.history or row.version != expected_version:
            raise ValueError("缺少原始稿或版本已变化")
        if not reason.strip() or not text.strip():
            raise ValueError("校对稿与理由不能为空")
        if source == "model":
            if not model or not prompt_version:
                raise ValueError("缺少模型或提示词版本")
            if row.history[-1].source == "manual":
                raise ValueError("自动校对不能覆盖人工修改")
        elif source != "manual" or model is not None or prompt_version is not None:
            raise ValueError("校对来源不一致")
        revision = Revision(
            text, _utc(at), source, reason, model=model, prompt_version=prompt_version
        )
        self._rows[segment.run_id, segment.seq] = replace(row, history=(*row.history, revision))

    def snapshot(self, *, at: datetime) -> Snapshot:
        """watermark 为连续完成数。ready_count 为允许带显式缺口分析的前缀长度。"""
        at = _utc(at)
        rows = tuple(self._rows.values())
        gaps: list[AudioSegment] = []
        watermark = ready = len(rows)
        for i, row in enumerate(rows):
            if row.history:
                continue
            watermark = min(watermark, i)
            if at - row.registered_at < self._wait:
                ready = i
                break
            gaps.append(row.segment)
        return Snapshot(rows, watermark, ready, tuple(gaps))
