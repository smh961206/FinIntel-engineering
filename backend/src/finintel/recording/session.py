"""已核验场次的状态归约。调用方需先核验身份、租约及旧进程退出。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from finintel.collection.rooms import Live

type SessionState = Literal["ACTIVE", "SUSPECT_END", "FINALIZING", "CLOSED", "INTERRUPTED"]
type RecorderState = Literal["STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPED"]


@dataclass(frozen=True, slots=True)
class Gap:
    start_ms: int
    end_ms: int
    reason: str
    precision: str


@dataclass(frozen=True, slots=True)
class Session:
    """首次确认 LIVE 后建立。session_id 是本地已匹配的场次，不能用房间号代替。"""

    session_id: UUID
    observed_at: datetime
    status: Live = "LIVE"
    state: SessionState = "ACTIVE"
    offline_since: datetime | None = None
    recorder: RecorderState = "STOPPED"
    manual_stop: bool = False
    run_no: int = 0
    last_end_ms: int | None = None
    gap_reason: str | None = None
    needs_confirmation: bool = False
    gap_precision: str | None = None

    def __post_init__(self) -> None:
        if self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("观测时间必须带 UTC 时区")

    def observe(
        self, status: Live, at: datetime, *, matched_session: UUID | None = None
    ) -> Session:
        if self.state in ("FINALIZING", "CLOSED") or at <= self.observed_at:
            return self
        if status == "LIVE":
            if matched_session is None:
                raise ValueError("开播必须先核验场次")
            state: SessionState = "ACTIVE" if matched_session == self.session_id else "FINALIZING"
            return replace(
                self,
                observed_at=at,
                status=status,
                state=state,
                offline_since=None,
                needs_confirmation=False,
            )
        if status == "UNKNOWN":
            state = "ACTIVE" if self.state == "SUSPECT_END" else self.state
            return replace(self, observed_at=at, status=status, state=state, offline_since=None)
        if status != "OFFLINE":
            raise ValueError("无效平台状态")
        since = self.offline_since or at
        state = "FINALIZING" if at - since >= timedelta(seconds=120) else "SUSPECT_END"
        return replace(self, observed_at=at, status=status, state=state, offline_since=since)

    def begin_run(self, *, resume: bool = False) -> Session:
        if (
            self.status != "LIVE"
            or self.state != "ACTIVE"
            or self.needs_confirmation
            or self.recorder not in ("STOPPED", "RECONNECT_WAIT")
            or (self.manual_stop and not resume)
        ):
            raise ValueError("不允许开录")
        return replace(self, recorder="STARTING", manual_stop=False, run_no=self.run_no + 1)

    def media(
        self, run_no: int, start_ms: int, end_ms: int, *, precision: str
    ) -> tuple[Session, Gap | None]:
        """接收按序封存的连续区间。偏移由 PTS 映射提供，不基于轮询时间猜测。"""
        if run_no != self.run_no or self.recorder not in ("STARTING", "RECORDING"):
            raise ValueError("无效录制代次")
        previous = self.last_end_ms
        if (
            not precision
            or end_ms <= start_ms
            or start_ms < (previous or 0)
            or (previous is None and start_ms != 0)
        ):
            raise ValueError("无效会话偏移")
        gap = None
        if previous is not None and start_ms > previous:
            gap = Gap(
                previous, start_ms, self.gap_reason or "MEDIA_GAP", self.gap_precision or precision
            )
        return replace(
            self, recorder="RECORDING", last_end_ms=end_ms, gap_reason=None, gap_precision=None
        ), gap

    def disconnected(self, run_no: int) -> Session:
        if run_no != self.run_no or self.recorder not in ("STARTING", "RECORDING"):
            raise ValueError("无效录制代次")
        return replace(
            self,
            recorder="RECONNECT_WAIT",
            needs_confirmation=True,
            gap_reason=self.gap_reason or "DISCONNECT",
        )

    def stop(self) -> Session:
        return replace(
            self,
            recorder="STOPPED",
            needs_confirmation=True,
            manual_stop=True,
            gap_reason=self.gap_reason or "MANUAL_STOP",
        )

    def sealed(self) -> Session:
        if self.state != "FINALIZING":
            raise ValueError("尚未确认结束")
        return replace(self, state="CLOSED", recorder="STOPPED")
