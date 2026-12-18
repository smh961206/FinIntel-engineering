"""ADR-064 仅对明确指定的一场 B 站直播触发一次有界录制。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from finintel.auth.bili_media import MEDIA_DENIED, MEDIA_OK, media_host
from finintel.auth.platform_sessions import PlatformSessions, SessionLease
from finintel.auth.poll_errors import Limited
from finintel.collection.rooms import Observation
from finintel.db.models import PlatformAccount
from finintel.db.session import Database

from .bili import BiliBinding, BiliPoll, _parse
from .candidates import _entries, _expiry
from .lease import PgLeaseStore, Ticket
from .preflight import PreflightBlocked, _require_current, _target
from .session import Session
from .supervisor import FeedGuard, MediaPermissionDenied, RecorderSupervisor, TrialStream

HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def signed_flv(payload: dict[str, object], mid: str, room: str) -> str:
    if _parse(payload, mid, room).status != "LIVE":
        raise PreflightBlocked("ROOM_UNAVAILABLE")
    data = payload["data"]
    info = data.get("playurl_info") if isinstance(data, dict) else None
    urls = info.get("playurl") if isinstance(info, dict) else None
    if isinstance(urls, dict):
        for protocol, _, url in _entries(urls):
            if protocol != "FLV":
                continue
            try:
                media_host(url)
            except ValueError:
                continue
            expiry = _expiry(url)
            if expiry and expiry <= datetime.now(UTC):
                continue
            return url
    raise PreflightBlocked("FLV_UNAVAILABLE")


async def flv_chunks(reader: asyncio.StreamReader, guard: FeedGuard) -> AsyncIterator[bytes]:
    """只传完整标签，不按字节截断帧。拒绝加密、超大或格式异常的标签。"""
    yield HEADER
    first = None
    loop = asyncio.get_running_loop()
    check = loop.time() + 2
    while True:
        tag = await reader.readexactly(11)
        size = int.from_bytes(tag[1:4])
        if tag[0] not in (8, 9, 18) or size > 4 * 1024**2 or tag[8:] != bytes(3):
            raise ValueError("FLV 标签无效")
        stamp = int.from_bytes(tag[7:8] + tag[4:7])
        if tag[0] != 18:
            if first is None:
                first = stamp
            if stamp - first >= 20000:
                return
        payload = await reader.readexactly(size + 4)
        if int.from_bytes(payload[-4:]) != size + 11:
            raise ValueError("FLV 长度无效")
        if loop.time() >= check:
            await guard()
            check = loop.time() + 2
        yield tag + payload


class BiliTrial:
    def __init__(
        self,
        scope: UUID,
        db: Database,
        sessions: PlatformSessions,
        read: Callable[[str, bytes], Awaitable[dict[str, object]]],
        root: Path,
        socket: Path,
        *,
        reviewed_run: UUID | None = None,
        rejected_preflight: UUID | None = None,
    ):
        self.scope = scope
        self.reviewed_run = reviewed_run
        self.rejected_preflight = rejected_preflight
        self.db = db
        self.sessions = sessions
        self.read = read
        self.root = root
        self.socket = socket
        self.used = False

    async def __call__(self, a: PlatformAccount, lease: SessionLease, session_id: UUID) -> None:
        if (
            self.used
            or a.platform != "bilibili"
            or not a.room_id
            or lease.platform != "bilibili"
            or session_id != self.scope
        ):
            return
        self.used = True
        room = a.room_id
        now = datetime.now(UTC)
        previous = BiliPoll(
            now,
            Observation("LIVE", binding=room),
            binding=BiliBinding(a.id, a.creator_id, a.external_uid, room, a.room_binding_revision),
            lease=lease,
        )
        writer: asyncio.StreamWriter | None = None
        reader: asyncio.StreamReader
        ticket: Ticket

        async def guard() -> None:
            record = await _require_current(self.sessions, previous)
            await _target(self.db, ticket, previous, final=True, feeding=True)
            if not self.sessions.current(lease, record):
                raise PreflightBlocked("LEASE_STALE")

        async def prepare(active: Ticket) -> FeedGuard:
            nonlocal writer, reader, ticket
            ticket = active
            async with asyncio.timeout(23):

                async def refresh(state: bytes) -> dict[str, object]:
                    return await self.read(room, state)

                payload = await self.sessions.request("bilibili", lease, refresh, guard=guard)
                url = signed_flv(payload, a.external_uid, room)
                await guard()
                await store.update(ticket, {"media_requested": True})
                await guard()
                reader, writer = await asyncio.open_unix_connection(self.socket)
                writer.write(f"{self.scope} {room} {url}\n".encode())
                await writer.drain()
                status = await reader.readexactly(4)
                if status == MEDIA_DENIED:
                    raise MediaPermissionDenied("PERMISSION_DENIED")
                if status != MEDIA_OK or await reader.readexactly(len(HEADER)) != HEADER:
                    raise PreflightBlocked("FLV_HEADER")
                await guard()
                await store.update(ticket, {})
                return guard

        async def chunks() -> AsyncIterator[bytes]:
            async with asyncio.timeout(25):
                async for piece in flv_chunks(reader, guard):
                    yield piece

        store = PgLeaseStore(
            self.db, rejected_preflight=self.rejected_preflight, reviewed_run=self.reviewed_run
        )
        log = logging.getLogger(__name__)
        try:
            async with asyncio.timeout(55):
                result = await RecorderSupervisor(self.root, store).capture(
                    Session(session_id, now),
                    a.creator_id,
                    TrialStream(chunks()),
                    start_ms=0,
                    before_start=prepare,
                )
            log.warning("B站试录已封存 segments=%d", len(result.videos))
        except Limited:
            raise
        except PreflightBlocked as exc:
            log.warning("B站试录拒绝 %s", exc.args[0])
        except Exception as exc:
            log.warning("B站试录停止 %s", type(exc).__name__)
        finally:
            if writer:
                writer.close()
