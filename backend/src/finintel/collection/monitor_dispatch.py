"""ADR-059，单个 Collector 内按平台共用的一页只读请求调度。尚未接入正式轮询。"""

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.auth.read_timeouts import verification_interrupted

type Source = Literal["stream", "live", "bili_video", "bili_opus", "douyin_post"]
type Key = tuple[UUID, Source]


class MonitorDeferred(Exception):
    """本轮已合并或等待限频写回。不能据此更新观测、检查点或任务。"""


@dataclass(frozen=True, slots=True)
class MonitorLimits:
    """由调用方提供同平台的共享约束。没有默认平台预算。"""

    concurrency: int
    requests: int
    window: float
    spacing: float
    age_after: float

    def __post_init__(self) -> None:
        if (
            type(self.concurrency) is not int
            or self.concurrency < 1
            or type(self.requests) is not int
            or self.requests < 1
            or not all(math.isfinite(n) and n > 0 for n in (self.window, self.age_after))
            or not math.isfinite(self.spacing)
            or not 0 <= self.spacing <= self.window
        ):
            raise ValueError("平台调度参数无效")


@dataclass(frozen=True, slots=True)
class _Waiting:
    rank: int
    since: float
    ready: asyncio.Future[None]

    def priority(self, now: float, age_after: float) -> tuple[int, float]:
        # 重连优先。其余按等待时间升到与开播检测同级，同级按先来先服务。
        if self.rank == 0:
            return (0, self.since)
        return (max(1, self.rank - int((now - self.since) / age_after)), self.since)


class MonitorDispatch:
    """每平台共用一个实例。每次只读一页，业务在可靠提交后另行申请下一页。"""

    def __init__(
        self,
        platform: Platform,
        sessions: PlatformSessions,
        limits: MonitorLimits,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.platform = platform
        self.sessions = sessions
        self.limits = limits
        self._clock = clock
        self._pending: dict[Key, _Waiting] = {}
        self._active: set[Key] = set()
        self._starts: deque[float] = deque()
        self._timer: asyncio.TimerHandle | None = None
        self._checking: Key | None = None
        self._limit_epoch = 0
        self._writing = 0
        self._failed = False
        self._verification = False

    def _require_open(self) -> None:
        if self._verification:
            raise MonitorDeferred("本人验证未完成")
        if self._failed or self._writing:
            raise MonitorDeferred("限频保存未确认")

    def _advance(self) -> None:
        """只在当前事件循环选择候选。预检通过后才记一次请求并分配下个名额。"""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._failed or self._verification:
            reason = "限频保存失败" if self._failed else "本人验证未完成"
            for job in self._pending.values():
                if not job.ready.done():
                    job.ready.set_exception(MonitorDeferred(reason))
            return
        if self._checking or self._writing or len(self._active) >= self.limits.concurrency:
            return
        now = self._clock()
        eligible = (k for k, v in self._pending.items() if not v.ready.done())
        key = min(
            eligible,
            key=lambda k: self._pending[k].priority(now, self.limits.age_after),
            default=None,
        )
        if key is None:
            return
        while self._starts and now >= self._starts[0] + self.limits.window:
            self._starts.popleft()
        if self._starts:
            deadline = self._starts[-1] + self.limits.spacing
            if len(self._starts) >= self.limits.requests:
                deadline = max(deadline, self._starts[0] + self.limits.window)
            if deadline > now:
                self._timer = asyncio.get_running_loop().call_later(deadline - now, self._advance)
                return
        self._checking = key
        self._active.add(key)
        self._pending.pop(key).ready.set_result(None)

    async def _record_limit(
        self, save: Callable[[float | None], Awaitable[None]], delay: float | None
    ) -> None:
        # 在提交冷却前也不能放行。较晚完成的其他预检要丢弃旧快照。
        self._limit_epoch += 1
        self._writing += 1
        try:
            await save(delay)
        except BaseException:
            # 未确定持久化结果时停止这一平台的新请求，交给上层报告并重建。
            self._failed = True
            raise
        finally:
            self._writing -= 1

    async def request[T](
        self,
        account_id: UUID,
        source: Source,
        lease: SessionLease,
        operation: Callable[[bytes], Awaitable[T]],
        *,
        guard: Callable[[], Awaitable[None]],
        save_limit: Callable[[float | None], Awaitable[None]],
        history: bool = False,
    ) -> T:
        """guard 每次从权威存储复核目标和平台冷却，save_limit 提交后才可返回。"""
        if source in ("stream", "live"):
            if history:
                raise ValueError("取流和开播检测不能声明为历史回溯")
            rank = 0 if source == "stream" else 1
        else:
            sources = (
                ("bili_video", "bili_opus") if self.platform == "bilibili" else ("douyin_post",)
            )
            if source not in sources:
                raise ValueError("作品来源与平台不符")
            if lease.direct or lease.grace:
                raise SessionBlocked("STALE", platform=self.platform)
            rank = 3 if history else 2
        if lease.platform != self.platform:
            raise SessionBlocked("STALE", platform=self.platform)
        key = (account_id, source)
        if key in self._active or key in self._pending:
            raise MonitorDeferred("相同账号与来源已有轮次")
        self._require_open()

        checked_epoch = self._limit_epoch

        async def current() -> None:
            nonlocal checked_epoch
            checked_epoch = self._limit_epoch
            self._require_open()
            await guard()
            self._require_open()
            if checked_epoch != self._limit_epoch:
                raise MonitorDeferred("限频状态已变更")

        async def send(state: bytes) -> T:
            # 目标守卫之后还有授权存储的异步复核，期间也可能收到另一请求的限频。
            self._require_open()
            if checked_epoch != self._limit_epoch:
                raise MonitorDeferred("限频状态已变更")
            self._starts.append(self._clock())
            self._checking = None
            self._advance()
            return await operation(state)

        ready = asyncio.get_running_loop().create_future()
        self._pending[key] = _Waiting(rank, self._clock(), ready)
        try:
            self._advance()
            await ready
            return await self.sessions.request(self.platform, lease, send, guard=current)
        except Limited as exc:
            await self._record_limit(save_limit, exc.delay)
            raise
        except VerificationStopped:
            # 其他目标可能已在 DouyinSession 内等待。会话再次调用守卫时必须停下。
            # 本轮不自动解除，后续需先核验授权、目标与持久化的等待状态。
            self._verification = True
            raise
        except asyncio.CancelledError as exc:
            if verification_interrupted() or isinstance(exc.__context__, VerificationStopped):
                self._verification = True
            raise
        except SessionBlocked as exc:
            if str(exc) == "LIMITED":
                await self._record_limit(save_limit, exc.retry_after)
            elif str(exc) == "VERIFY":
                self._verification = True
            raise
        finally:
            self._pending.pop(key, None)
            self._active.discard(key)
            if self._checking == key:
                self._checking = None
            self._advance()
