from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from finintel_poc01.disk_policy import (
    GIB,
    Pressure,
    Reference,
    pressure,
    releasable,
    spool_admitted,
)

NOW = datetime(2026, 12, 17, tzinfo=UTC)
EXPIRED = Reference("video", NOW - timedelta(days=1))


@pytest.mark.parametrize(
    ("total", "free", "expected"),
    [
        (200, 41, Pressure.NORMAL),
        (200, 40, Pressure.WARN),
        (200, 20, Pressure.PAUSE_NEW),
        (200, 10, Pressure.STOP_ACTIVE),
        (16, 10, Pressure.WARN),
        (16, 5, Pressure.PAUSE_NEW),
        (4, 2, Pressure.STOP_ACTIVE),
        (16, 0, Pressure.STOP_ACTIVE),
    ],
)
def test_either_threshold_triggers(total: int, free: int, expected: Pressure) -> None:
    assert pressure(total * GIB, free * GIB, Pressure.NORMAL) == expected


@pytest.mark.parametrize("paused", [Pressure.PAUSE_NEW, Pressure.STOP_ACTIVE])
def test_recovery_requires_both_margins(paused: Pressure) -> None:
    assert pressure(200 * GIB, 30 * GIB, paused) == paused
    assert pressure(40 * GIB, 10 * GIB, paused) == paused
    assert pressure(200 * GIB, 31 * GIB, paused) == Pressure.WARN
    assert pressure(40 * GIB, 11 * GIB, paused) == Pressure.NORMAL
    assert pressure(40 * GIB, 0, paused) == Pressure.STOP_ACTIVE


@pytest.mark.parametrize("total,free", [(0, 0), (1, -1), (10, 11)])
def test_invalid_measurement_is_not_healthy(total: int, free: int) -> None:
    with pytest.raises(ValueError):
        pressure(total, free, Pressure.NORMAL)


@pytest.mark.parametrize(
    "protected",
    [
        Reference("audio", NOW - timedelta(days=30), frozenset({"waiting_budget"})),
        replace(EXPIRED, holds=frozenset({"pending_asr"})),
        replace(EXPIRED, holds=frozenset({"export"})),
        replace(EXPIRED, holds=frozenset({"backup"})),
        replace(EXPIRED, pinned=True),
        replace(EXPIRED, active_io=True),
        replace(EXPIRED, expires_at=None),
        replace(EXPIRED, expires_at=NOW.replace(tzinfo=None)),
        replace(EXPIRED, expires_at=NOW + timedelta(seconds=1)),
        replace(EXPIRED, kind="text"),
        replace(EXPIRED, kind="image"),
    ],
)
def test_any_protected_reference_prevents_shared_blob_release(protected: Reference) -> None:
    assert not releasable((EXPIRED, protected), NOW)
    assert not releasable((protected, EXPIRED), NOW)


def test_release_preview_requires_all_references_and_expiry() -> None:
    assert not releasable((), NOW)
    assert not releasable((EXPIRED,), NOW.replace(tzinfo=None))
    audio = Reference("audio", NOW)
    assert not releasable((EXPIRED, audio), NOW - timedelta(microseconds=1))
    assert releasable((EXPIRED, audio), NOW)


def test_spool_cannot_exceed_byte_or_age_limit() -> None:
    assert spool_admitted(90, 10, 59, capacity=100, max_age_s=60)
    assert not spool_admitted(90, 11, 59, capacity=100, max_age_s=60)
    assert not spool_admitted(1, 1, 60, capacity=100, max_age_s=60)
    with pytest.raises(ValueError):
        spool_admitted(-1, 10, 0, capacity=100, max_age_s=60)
