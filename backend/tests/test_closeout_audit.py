"""下播核验仅输出证据摘要，不能以空队列、时间重叠或模拟结果认定完成。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from finintel.live_health import StageHealth
from finintel.recording import closeout_patrol as monitor
from finintel.recording.closeout_audit import FeeRow, billing, conclusion, ranges, reason, tracks


def test_distinct_tracks_and_unknown() -> None:
    result = tracks([(0, 50), (40, 90), (92, 100)], [(0, 98)])
    assert result["录像覆盖"] == 98
    assert result["录像有音频未登记"] == ranges([(98, 100)])
    assert result["音频有录像未登记"] == ranges([(90, 92)])
    assert tracks([], [])["音频终点"] is None
    assert reason("https://private.example") == "OTHER"
    gaps = ranges([(i * 2, i * 2 + 1) for i in range(30)])
    assert gaps["区间数"] == 30
    assert gaps["毫秒"] == 30
    assert len(gaps["前十段"]) == 10


def test_local_billing_scope() -> None:
    a, b = uuid4(), uuid4()

    def first(charge: bool) -> FeeRow:
        return (a, "settled", "vendor", "secret", charge, "clip")

    assert billing([])["结论"] == "证据不足"
    assert billing([first(True), first(False)])["结论"] == "本地未见重复"
    repeat = billing([first(True), (b, "settled", "vendor", "secret", True, "clip")])
    assert repeat["同音频多笔扣费"] == 1
    assert repeat["同请求跨预留"] == 1
    assert "secret" not in str(repeat)
    other = billing([first(True), (b, "settled", "other", "secret", True, None)])
    assert other["同请求跨预留"] == 0
    assert billing([(a, "settled", "vendor", None, True, None)])["结论"] == "证据不足"
    assert billing([(b, "unknown", None, None, None, None)])["结论"] == "待对账"
    assert billing([(b, "settled", None, None, None, None)])["已结无账本"] == 1


@pytest.mark.parametrize(
    ("change", "missing", "expected"),
    [
        ({}, 0, "已完成"),
        ({}, 1, "材料未覆盖"),
        ({"running": 1}, 0, "处理中"),
        ({"reconciling": 1}, 0, "费用待对账"),
        ({"unrecovered_failures": 1}, 0, "任务待复核"),
        ({"state": "CANCELLED"}, 0, "任务待复核"),
    ],
)
def test_receipt(change: dict[str, object], missing: int, expected: str) -> None:
    stage = StageHealth(
        kind="asr",
        stage="转写",
        pending=0,
        running=0,
        failures=0,
        retries=0,
        last_at=datetime.now(UTC),
        last_error=None,
        last_task_id=uuid4(),
        state="SUCCESS",
    )
    assert conclusion([stage.model_copy(update=change)], "asr", missing, True) == expected
    assert conclusion([], "asr", 0, True) == "缺少任务证据"
    assert conclusion([stage], "asr", 0, False) == "没有可核验输入"


def test_rotation_and_retirement() -> None:
    now = datetime.now(UTC)
    a, b, c = uuid4(), uuid4(), uuid4()
    checked = {a: monitor.Check(now, "a"), b: monitor.Check(now - timedelta(minutes=1), "b")}
    assert monitor.choose([a, b, c], checked, now) == c
    assert monitor.choose([a, b], checked, now) == b
    assert monitor.choose([a], checked, now - timedelta(seconds=1)) is None
    assert b not in checked


def test_error_isolated_and_unchanged_result_suppressed() -> None:
    sid = uuid4()
    database = MagicMock()
    db = database.session.return_value.__aenter__.return_value
    db.execute.return_value = MagicMock()
    db.execute.return_value.one.return_value = (MagicMock(), "douyin")
    checked: dict[UUID, monitor.Check] = {}
    with (
        patch.object(monitor, "page_snapshot", new_callable=AsyncMock),
        patch.object(monitor, "recording_protected", return_value=False),
        patch.object(monitor, "candidates", return_value=[sid]),
        patch.object(
            monitor,
            "inspect_session",
            side_effect=[ValueError("secret"), {"ok": True}, {"ok": True}],
        ),
    ):
        error = asyncio.run(monitor.check_once(database, checked))
        assert error
        assert error["核验失败"] == "ValueError"
        assert "secret" not in str(error)
        for changed in (True, False):
            checked[sid] = monitor.Check(datetime.now(UTC), checked[sid].digest)
            result = asyncio.run(monitor.check_once(database, checked))
            assert bool(result) == changed


def test_session_must_be_unique() -> None:
    a = UUID("12345678-1234-1234-1234-123456789abc")
    b = UUID("12345678-2345-1234-1234-123456789abc")
    assert monitor.session_filter([a, b], a) == [a]
    assert monitor.session_filter([a, b], "123456782345") == [b]
    assert monitor.session_filter([a, b], "ab234567") == []
    with pytest.raises(ValueError, match="不唯一"):
        monitor.session_filter([a, b], "12345678")
    with pytest.raises(ValueError, match="格式"):
        monitor.session_filter([a, b], "1234%")


def test_revision_latency_is_never_substituted_for_first_publication() -> None:
    from finintel.db.models import LiveSession
    from finintel.recording.closeout_audit import publication_times

    ended = datetime.now(UTC)
    live = LiveSession(id=uuid4(), content_id=uuid4(), ended_at=ended)
    first = (1, ended + timedelta(seconds=15), False)
    latest = (3, ended + timedelta(seconds=45), True)
    db = MagicMock()
    db.execute = AsyncMock(return_value=[latest, first])
    assert asyncio.run(publication_times(db, live, uuid4())) == {
        "首版落库毫秒": 15000,
        "当前版落库毫秒": 45000,
        "当前版次": 3,
    }
    for rows in ([latest], [first], [(1, ended - timedelta(seconds=1), True)]):
        db.execute.return_value = rows
        assert asyncio.run(publication_times(db, live, uuid4()))["首版落库毫秒"] is None
