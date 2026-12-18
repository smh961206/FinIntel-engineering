"""仅用于 ADR-053 断网合成演练的私有消息。"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from finintel.auth.handoff import Pointer, Rejected

MAX_REQUEST = 2048
MAX_RESPONSE = 710000


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)
    owner: UUID
    proof: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class Start(Binding):
    action: Literal["start"]


class Bound(Binding):
    scan: UUID


class Read(Bound):
    action: Literal["read", "qr", "cancel"]


class Send(Bound):
    action: Literal["input"]
    key: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)
    event: Pointer = Field(repr=False)


Command = Annotated[Start | Read | Send, Field(discriminator="action")]
COMMAND = TypeAdapter(Command)


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)
    status: Literal[200, 204, 400, 403, 404, 409, 410, 422, 503]
    scan: UUID | None = None
    expires: datetime | None = None
    phase: Literal["waiting", "qr"] | None = None
    generation: str | None = Field(default=None, pattern="^[0-9a-f]{32}$", repr=False)
    sequence: int | None = Field(default=None, ge=1, le=512)
    png: str | None = Field(default=None, max_length=699052, repr=False)


async def call(path: Path, cmd: Command) -> Reply:
    """单请求单连接，任何不确定回执均不重试。"""
    try:
        async with asyncio.timeout(1.5):
            reader, writer = await asyncio.open_unix_connection(path, limit=MAX_RESPONSE)
            try:
                writer.write(cmd.model_dump_json().encode() + b"\n")
                await writer.drain()
                reply = Reply.model_validate_json(await reader.readuntil(b"\n"))
            finally:
                writer.close()
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        raise Rejected(503) from None
    if reply.status >= 400:
        raise Rejected(reply.status)
    return reply
