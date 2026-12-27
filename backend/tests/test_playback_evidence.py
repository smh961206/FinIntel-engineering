"""AT-003 回放缺口的证据等级和两组区间上限。仅模拟查询和直播窗口。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import RecordingGap, RecordingRun
from finintel.db.session import Database
from finintel.recording import playback
from finintel.recording.live_hls import LiveWindow
from finintel.recording.media_discontinuity import MEDIA_DISCONTINUITY


def media_gap(start: int) -> RecordingGap:
    return RecordingGap(
        start_ms=start, end_ms=start + 250, reason=MEDIA_DISCONTINUITY, precision="PTS"
    )


def outer_gap(start: int) -> RecordingGap:
    return RecordingGap(
        start_ms=start, end_ms=start + 1000, reason="DISCONNECT", precision="WALL_CLOCK_ESTIMATE"
    )


def index(gaps: list[RecordingGap], *, live_start: int | None = None) -> playback.LivePlayback:
    def scalars(query: Select[Any]) -> object:
        entity = query.column_descriptions[0]["entity"]
        if entity is RecordingGap:
            # 模拟数据库执行实际 LIMIT，避免无条件返回全部记录掩盖混合查询截断。
            return gaps[: query._limit]
        assert entity is RecordingRun
        return SimpleNamespace(all=lambda: [])

    database = MagicMock(spec=Database, session_factory=MagicMock())
    db = MagicMock(spec=AsyncSession)
    database.session_factory.begin.return_value.__aenter__.return_value = db
    db.get.return_value = True
    video = SimpleNamespace(id=uuid4(), start_ms=0, end_ms=3000)
    db.execute.side_effect = [
        None,
        SimpleNamespace(scalar_one=lambda: datetime.now(UTC)),
        [(video, None, None, SimpleNamespace(id=uuid4()), uuid4())],
    ]
    db.scalars.side_effect = scalars
    active = None
    if live_start is not None:
        window = LiveWindow(run_id=uuid4(), start_ms=live_start, end_ms=live_start + 1000)
        active = SimpleNamespace(window=window)
    with (
        patch.object(playback, "MAX_SPANS", 3),
        patch.object(playback, "_status", return_value=200),
        patch.object(playback, "snapshot", AsyncMock(return_value=active)),
    ):
        return asyncio.run(playback.playback_index(database, uuid4()))


@pytest.mark.parametrize(
    ("precision", "start", "end"),
    [
        ("WALL_CLOCK_ESTIMATE", 0, 250),
        ("UNKNOWN", 0, 250),
        ("PTS", 0, None),
        ("PTS", 0, float("inf")),
        ("PTS", False, 250),
        ("PTS", -1, 250),
        ("PTS", 250, 250),
        ("PTS", 251, 250),
    ],
)
def test_unverified_media_gap_is_a_conflict(
    precision: str, start: int, end: int | float | None
) -> None:
    gap = RecordingGap(reason=MEDIA_DISCONTINUITY, precision=precision, start_ms=start, end_ms=end)
    with pytest.raises(HTTPException) as error:
        index([gap])
    assert error.value.status_code == 409


def test_both_arrays_can_reach_their_limits_without_losing_a_gap() -> None:
    result = index(
        [media_gap(1000), outer_gap(4000), media_gap(500), outer_gap(3000), media_gap(0)],
        live_start=5000,
    )
    assert [(s.start_ms, s.gap_precision) for s in result.items] == [
        (0, None),
        (3000, "WALL_CLOCK_ESTIMATE"),
        (4000, "WALL_CLOCK_ESTIMATE"),
    ]
    assert [(s.start_ms, s.end_ms, s.gap_precision) for s in result.media_gaps] == [
        (0, 250, "PTS"),
        (500, 750, "PTS"),
        (1000, 1250, "PTS"),
    ]
    assert result.live is not None


@pytest.mark.parametrize(
    ("gaps", "live_start"),
    [
        ([media_gap(500 * i) for i in range(4)], None),
        ([outer_gap(3000), outer_gap(4000), outer_gap(5000)], None),
        ([outer_gap(3000), outer_gap(4000)], 5500),
    ],
)
def test_each_array_rejects_overflow_including_live_bridge(
    gaps: list[RecordingGap], live_start: int | None
) -> None:
    with pytest.raises(HTTPException) as error:
        index(gaps, live_start=live_start)
    assert error.value.status_code == 409
