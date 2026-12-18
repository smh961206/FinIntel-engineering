"""开录前重新验证授权、绑定与合成候选，任何失败都不能降级。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.platform_sessions import PlatformSessions, SessionLease
from finintel.collection.rooms import Observation
from finintel.db.models import PlatformAccount
from finintel.recording.bili import BiliBinding, BiliPoll
from finintel.recording.candidates import Candidate, CandidateReview
from finintel.recording.lease import Ticket
from finintel.recording.preflight import PreflightBlocked, preflight_bili


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("ok", None),
        ("expired", "MEDIA_UNAVAILABLE"),
        ("future", "NOT_LIVE"),
        ("lost", "LEASE_STALE"),
        ("stale", "TARGET_STALE"),
        ("offline", "NOT_LIVE"),
        ("no_media", "MEDIA_UNAVAILABLE"),
        ("replaced", "LEASE_STALE"),
        ("revoked", "LEASE_STALE"),
        ("late_revoked", "LEASE_STALE"),
    ],
)
def test_preflight(case: str, error: str | None) -> None:
    async def run() -> None:
        now = datetime.now(UTC)
        ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1)
        binding = BiliBinding(uuid4(), ticket.creator_id, "1", "2", 1)
        lease = SessionLease("bilibili", uuid4(), b"synthetic", 1, 60)
        expires = now if case == "expired" else now + timedelta(minutes=1)
        media = CandidateReview("READY", (Candidate("FLV", 80, expires),))
        previous = BiliPoll(now, Observation("LIVE", binding="2"), media, binding, lease)
        current = previous
        if case == "future":
            previous = replace(previous, at=expires)
        if case == "offline":
            current = replace(current, observation=Observation("OFFLINE"))
        if case == "no_media":
            current = replace(current, candidates=CandidateReview("EXPIRY_UNKNOWN"))
        if case == "replaced":
            current = replace(current, lease=replace(lease))
        sessions = Mock(spec=PlatformSessions)
        sessions.store = AsyncMock()
        sessions.current.side_effect = [case != "lost", case != "revoked", case != "late_revoked"]
        database = Mock()
        account = PlatformAccount()
        with (
            patch("finintel.recording.preflight._target") as target,
            patch("finintel.recording.preflight.poll_bili", return_value=current) as poll,
        ):
            target.side_effect = [
                account,
                PreflightBlocked("TARGET_STALE") if case == "stale" else account,
            ]
            if error:
                with pytest.raises(PreflightBlocked, match=error):
                    await preflight_bili(database, sessions, Mock(), ticket, previous)
            else:
                await preflight_bili(database, sessions, Mock(), ticket, previous)
                assert target.await_count == 2
                target.assert_awaited_with(database, ticket, previous, final=True)
            if case in {"future", "expired", "lost"}:
                poll.assert_not_awaited()
            else:
                poll.assert_awaited_once()
                assert poll.await_args is not None
                assert poll.await_args.kwargs["expected_lease"] is lease

    asyncio.run(run())
