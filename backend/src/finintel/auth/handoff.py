"""ADR-053 接管的单会话操作权。仅内存，禁止由客户端指定显示源。"""

import asyncio
import base64
import hashlib
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Pointer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    generation: str = Field(pattern=r"^[0-9a-f]{32}$", repr=False)
    sequence: int = Field(ge=1, le=512)
    phase: Literal["down", "move", "up"]
    x: int = Field(ge=0, lt=320, repr=False)
    y: int = Field(ge=0, lt=96, repr=False)


class Rejected(Exception):
    def __init__(self, status: int):
        self.status = status
        super().__init__("接管请求已拒绝")


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class HandoffLease:
    """仅由会话创建者构造。同步占用事件，等待浏览器期间撤销无需等待锁。"""

    def __init__(self, owner: UUID, scan: UUID, token: str, deadline: float):
        if not re.fullmatch("[0-9a-f]{64}", token):
            raise Rejected(403)
        self._owner = owner
        self.scan = scan
        self._token = digest(token)
        self._deadline = deadline
        self._seen: set[bytes] = set()
        self._busy = False
        self._revoked = False

    def authorize(self, owner: UUID, scan: UUID, token: str) -> None:
        if (
            owner != self._owner
            or scan != self.scan
            or not secrets.compare_digest(digest(token), self._token)
        ):
            raise Rejected(403)
        self.check()

    def check(self) -> None:
        if self._revoked or time.monotonic() >= self._deadline:
            self.revoke()
            raise Rejected(410)

    def claim(self, key: str) -> None:
        self.check()
        hashed = digest(key)
        if (
            self._busy
            or hashed in self._seen
            or not 1 <= len(key) <= 128
            or len(self._seen) >= 1024
        ):
            self.revoke()
            raise Rejected(409)
        self._seen.add(hashed)
        self._busy = True

    def finish(self) -> None:
        self.check()
        if not self._busy:
            raise Rejected(409)
        self._busy = False

    def revoke(self) -> None:
        self._revoked = True
        self._seen.clear()


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    owner: UUID
    proof: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class HandoffFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    generation: str = Field(pattern=r"^[0-9a-f]{32}$", repr=False)
    sequence: int = Field(ge=1, le=512)
    expires_at: datetime
    png: str = Field(min_length=4, max_length=699052, repr=False)


class ManualSession:
    """单次扫码操作权。仅适配器可以发起交接，客户端不能指定操作对象。"""

    def __init__(
        self, binding: Binding, scan: UUID, expires: datetime, withdraw: Callable[[], None]
    ):
        self._withdraw = withdraw
        self.expires = expires
        self.scan = scan
        self.lease = HandoffLease(
            binding.owner,
            scan,
            binding.proof,
            time.monotonic() + (expires - datetime.now(UTC)).total_seconds(),
        )
        self._receiver: Callable[[Pointer], Awaitable[None]] | None = None
        self._done = asyncio.Event()
        self._png = ""
        self._generation = ""
        self._next = 1
        self._last = 0.0

    @property
    def active(self) -> bool:
        return self._receiver is not None

    def authorize(self, binding: Binding | None) -> None:
        if binding is None:
            raise Rejected(403)
        self.lease.authorize(binding.owner, self.scan, binding.proof)

    def close(self) -> None:
        self.lease.revoke()
        self._receiver = None
        self._png = ""
        self._done.set()

    def _update(self, png: bytes) -> None:
        if (
            len(png) > 524288
            or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or not 1 <= int.from_bytes(png[16:20], "big") <= 640
            or not 1 <= int.from_bytes(png[20:24], "big") <= 640
        ):
            self.close()
            raise Rejected(409)
        self._png = base64.b64encode(png).decode("ascii")

    async def interact(
        self,
        png: bytes,
        receiver: Callable[[Pointer], Awaitable[None]],
        *,
        redraw: Callable[[], Awaitable[bytes | None]] | None = None,
    ) -> None:
        self.lease.check()
        if self.active:
            self.close()
            raise Rejected(409)
        self._withdraw()
        self._done.clear()
        self._generation = secrets.token_hex(16)
        self._update(png)
        self._next = 1
        self._last = time.monotonic()
        self._receiver = receiver
        try:
            while not self._done.is_set():
                self._check_idle()
                try:
                    await asyncio.wait_for(self._done.wait(), 0.12 if redraw else 0.2)
                except TimeoutError:
                    if redraw:
                        current = await redraw()
                        if self._done.is_set():
                            break
                        if current is None:
                            break
                        self._update(current)
            self.lease.check()
        finally:
            self._receiver = None
            self._png = ""

    def _check_idle(self) -> None:
        self.lease.check()
        if time.monotonic() - self._last >= 2:
            self.close()
            raise Rejected(410)

    def frame(self) -> HandoffFrame | None:
        if not self.active:
            return None
        self._check_idle()
        self._last = time.monotonic()
        return HandoffFrame(
            generation=self._generation,
            sequence=self._next,
            png=self._png,
            expires_at=min(self.expires, datetime.now(UTC) + timedelta(seconds=2)),
        )

    async def send(self, key: str, event: Pointer) -> None:
        try:
            self._check_idle()
            self.lease.claim(key)
            receive = self._receiver
            if (
                receive is None
                or event.generation != self._generation
                or event.sequence != self._next
                or (event.phase == "down") != (self._next == 1)
                or (self._next == 512 and event.phase != "up")
            ):
                raise Rejected(409)
            self._last = time.monotonic()
            async with asyncio.timeout(1):
                await receive(event)
            self.lease.finish()
            if event.phase == "up":
                self._receiver = None
                self._png = ""
                self._done.set()
            else:
                self._next += 1
        except BaseException:
            self.close()
            raise
