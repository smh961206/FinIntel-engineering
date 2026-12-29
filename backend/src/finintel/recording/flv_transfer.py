"""配置变化后只在当前进程内短暂保留一条连接，领取前不消费或交付后续媒体。"""

import asyncio
from dataclasses import dataclass, field
from uuid import UUID


@dataclass(slots=True, repr=False)
class FlvTransfer:
    session_id: UUID
    prior_id: UUID
    identity: str
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    prefix: tuple[bytes, ...]
    host: str
    source: str
    expires: float = field(init=False)
    timer: asyncio.TimerHandle = field(init=False)

    def __post_init__(self) -> None:
        loop = asyncio.get_running_loop()
        self.expires = loop.time() + 15
        self.timer = loop.call_at(self.expires, self.close)

    def close(self) -> None:
        self.timer.cancel()
        if not self.writer.is_closing():
            self.writer.close()

    def claim(self, session_id: UUID, prior_id: UUID, identity: str) -> bool:
        if (
            self.timer.cancelled()
            or asyncio.get_running_loop().time() >= self.expires
            or (session_id, prior_id, identity) != (self.session_id, self.prior_id, self.identity)
            or self.writer.is_closing()
            or self.reader.at_eof()
            or self.reader.exception() is not None
        ):
            if not self.timer.cancelled():
                self.close()
            return False
        self.timer.cancel()
        return True
