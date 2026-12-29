"""不改变文件或录制状态的录制盘站内预警。"""

import asyncio
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from finintel.notice_live import LiveAssessment
from finintel.notice_storage import GIB, PRESSURE, UNKNOWN, MediaSpaceProbe, Space, storage_signals


@pytest.mark.parametrize(
    ("used", "free", "level"),
    [
        (799, 201, None),
        (800, 200, "warning"),
        (899, 101, "warning"),
        (900, 100, "critical"),
        (1, 11, None),
        (1, 10, "warning"),
        (1, 6, "warning"),
        (1, 5, "critical"),
        (1, 0, "critical"),
    ],
)
def test_media_space_thresholds(used: int, free: int, level: str | None) -> None:
    scope = LiveAssessment()
    signals = storage_signals(Space((used + free) * GIB, used * GIB, free * GIB), scope)
    if not level:
        assert not signals
        assert PRESSURE + "critical" in scope.resolutions
    else:
        (signal,) = signals
        assert signal.severity == level
        assert signal.key == PRESSURE + level
        assert signal.target == "system"
        assert signal.object_id is None
        assert signal.key not in scope.resolutions
    assert not scope.unverified_prefixes


def test_unavailable_probe_preserves_previous_alerts_and_other_unverified_scopes() -> None:
    probe = MediaSpaceProbe(Path("/redacted"))
    with patch("shutil.disk_usage", side_effect=[OSError("secret"), Space(0, 0, 0)]):
        for _ in range(2):
            scope = LiveAssessment(unverified_prefixes=("auth:",))
            (signal,) = storage_signals(asyncio.run(probe.read()), scope)
            assert signal.key == UNKNOWN
            assert "secret" not in signal.body
            assert scope.unverified_prefixes == ("auth:", PRESSURE)
            assert not scope.resolutions


def test_delayed_probe_does_not_stack_or_publish_old_free_space() -> None:
    release = threading.Event()

    def delayed(root: Path) -> Space:
        release.wait(timeout=3)
        return Space(100 * GIB, GIB, 99 * GIB)

    async def exercise() -> None:
        probe = MediaSpaceProbe(Path("/redacted"))
        with patch("shutil.disk_usage", side_effect=delayed) as usage:
            try:
                assert await probe.read(wait_seconds=0.01) is None
                assert await probe.read() is None
                assert probe.pending
            finally:
                release.set()
            await probe.pending
            usage.assert_called_once()
        current = Space(100 * GIB, 99 * GIB, GIB)
        with patch("shutil.disk_usage", return_value=current):
            assert await probe.read() == current

    asyncio.run(exercise())
