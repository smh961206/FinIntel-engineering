"""临时 PG17、假平台和合成 FLV，真实 FFmpeg 及私有套接字。"""

import asyncio
import os
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Never, NotRequired, TypedDict, cast
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from live_fixture import idle_archive_dsn
from sqlalchemy import select
from test_bili_start import _flv

from finintel.auth.bili_media import serve_media
from finintel.auth.egress import Resolver
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import IdentityAdapter, PlatformSessions, Verdict
from finintel.auth.poll_errors import EnterUnavailable, PollTemporary
from finintel.collection.live_sessions import notify_session, observe_session
from finintel.collection.rooms import Observation
from finintel.db.models import (
    Creator,
    DomainEvent,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.acceptance import inspect_session, next_session, watch
from finintel.recording.archive_check import check_reconnections
from finintel.recording.automatic import AutoRecorder
from finintel.recording.bili import BiliBinding
from finintel.recording.bili_trial import BiliTrial
from finintel.recording.hls_input import HlsInput
from finintel.recording.input_journal import InputJournal
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.media_progress import MediaStalled
from finintel.recording.observation import sample
from finintel.recording.playback import playback_index
from finintel.recording.reconcile import reconcile_expired
from finintel.recording.rolling import RollingIndex
from finintel.recording.supervisor import (
    FeedGuard,
    RecorderProcessFailed,
    RecorderSupervisor,
    TrialStream,
    _claim,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


class _DouyinRoom(TypedDict):
    id_str: str | None
    owner: NotRequired[dict[str, str]]
    status: int
    stream_url: dict[str, dict[str, str]]


@pytest.mark.parametrize(
    ("platform", "restart", "process_failure"),
    [
        ("bilibili", False, False),
        ("douyin", False, False),
        ("douyin", False, True),
        ("bilibili", True, False),
        ("bilibili", False, True),
    ],
)
def test_auto_record(
    tmp_path: Path, platform: Platform, restart: bool, process_failure: bool
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, restart, process_failure))


async def fail_after_prefix(
    supervisor: RecorderSupervisor,
    _fds: tuple[int, ...],
    folder: Path,
    ticket: Ticket,
    _source: bytes | TrialStream,
    index: RollingIndex,
    _before_feed: FeedGuard | None,
) -> None:
    for i in range(6):
        (folder / f"spool-{i:06d}.ts").write_bytes(b"fixture")
    (folder / "spool.csv").write_text(
        "".join(f"spool-{i:06d}.ts,{i * 6},{(i + 1) * 6}\n" for i in range(5))
    )
    (folder / "video-000000.mkv").write_bytes(str(ticket.run_id).encode())
    (folder / "video-000001.mkv").write_bytes(b"unverified")
    (folder / "video.csv").write_text("video-000000.mkv,0,20\n")
    prefix = index.checkpoint()
    assert prefix
    await supervisor.store.update(ticket, prefix)
    raise RecorderProcessFailed("合成子进程退出")


@pytest.mark.parametrize(
    "fault",
    [
        "cdn",
        "backup",
        "not_found",
        "review",
        "network",
        "redirect",
        "orphan",
        "orphan_network",
        "denied",
        "limit",
        "monitor_bili_hint",
    ],
)
def test_auto_record_recovery(tmp_path: Path, fault: str) -> None:
    asyncio.run(verify(tmp_path.resolve(), "bilibili", False, fault.startswith("orphan"), fault))


@pytest.mark.parametrize("fault", ["precheck_retry", "partial_header", "partial_status"])
def test_bili_uses_same_in_run_transient_recovery(tmp_path: Path, fault: str) -> None:
    # 与抖音一致：监控响应已核实 LIVE 后，预检固定网络/首包瞬时故障在同一
    # 运行内快速复验；首个合法前缀中断的候选被丢弃，剩余已核验候选可成功。
    asyncio.run(verify(tmp_path.resolve(), "bilibili", False, False, fault))


@pytest.mark.parametrize(
    "fault",
    [
        "enter",
        "enter_limit",
        "enter_rejected",
        "enter_conflict",
        "enter_review",
        "douyin_redirect_review",
        "partial_header",
        "partial_status",
        "midstream_cut",
        "reflow_ready",
        "reflow_fallback",
        "monitor_reflow_hint",
        "monitor_enter_hint",
        "precheck_retry",
        "orphan_enter",
        "network",
        "not_found",
        "redirect",
        "douyin_redirect_next",
        "denied",
        "limit",
        "orphan",
        "orphan_network",
    ],
)
def test_douyin_record_recovery(tmp_path: Path, fault: str) -> None:
    asyncio.run(verify(tmp_path.resolve(), "douyin", False, fault.startswith("orphan"), fault))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_clean_eof_uses_fresh_live_observation_before_reconnecting(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "clean_eof"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("commit_during_read", [False, True])
def test_clean_eof_waits_for_recheck_slower_than_base_deadline(
    tmp_path: Path, platform: Platform, commit_during_read: bool
) -> None:
    asyncio.run(
        verify(
            tmp_path.resolve(),
            platform,
            False,
            False,
            "clean_eof_slow",
            commit_during_read=commit_during_read,
        )
    )


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_open_flv_stall_releases_egress_and_recovers_same_recording(
    tmp_path: Path, platform: Platform
) -> None:
    # 第二条连接正常结束时故意让主动复核挂起。缩短本例 EOF 等待，
    # 仍验证复核被取消及同场次媒体完整封存。
    with (
        patch("finintel.recording.bili_trial.MEDIA_IDLE_SECONDS", 0.5),
        patch("finintel.recording.bili_trial.EOF_RECHECK_WAIT_SECONDS", 1.0),
    ):
        asyncio.run(verify(tmp_path.resolve(), platform, False, False, "media_stall"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_transient_offline_drains_still_arriving_media(tmp_path: Path, platform: Platform) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "offline_drain"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_stale_monitor_does_not_stop_still_arriving_media(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "stale_drain"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("format_name", ["mpegts", "fmp4"])
def test_official_hls_fallback_persists_and_archives_complete_video(
    tmp_path: Path, platform: Platform, format_name: str
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, f"hls_{format_name}"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("fault", ["hls_switch", "config_change", "config_transfer"])
def test_active_flv_can_switch_input_in_same_live_session(
    tmp_path: Path, platform: Platform, fault: str
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, fault))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_hls_network_interruption_refreshes_same_recording(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "hls_refresh"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_dns_failure_then_hung_playlist_keeps_every_ts_in_one_run(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "hls_reopen"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_hls_empty_start_preserves_automatic_retry(tmp_path: Path, platform: Platform) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "hls_no_media"))


def test_douyin_repeated_hls_stalls_then_ninth_flv(tmp_path: Path) -> None:
    asyncio.run(verify(tmp_path.resolve(), "douyin", False, False, "hls_repeated"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_hls_stall_rechecks_flv_before_hls_even_with_legacy_preference(
    tmp_path: Path, platform: Platform
) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "hls_retry_flv"))


@pytest.mark.parametrize(
    "fault",
    ["hls_fresh_flv", "fresh_flv_only", "fresh_flv_overlap", "fresh_flv_rejected", "mixed_start"],
)
def test_douyin_refreshes_official_flv_before_hls_fallback(tmp_path: Path, fault: str) -> None:
    asyncio.run(verify(tmp_path.resolve(), "douyin", False, False, fault))


def test_bili_learns_successful_play_url_for_next_live(tmp_path: Path) -> None:
    asyncio.run(verify(tmp_path.resolve(), "bilibili", False, False, "learned_bili_route"))


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_capture_writes_before_slow_processor_start(tmp_path: Path, platform: Platform) -> None:
    asyncio.run(verify(tmp_path.resolve(), platform, False, False, "slow_processor"))


async def verify(
    root: Path,
    platform: Platform,
    restart: bool,
    process_failure: bool,
    fault: str = "",
    *,
    commit_during_read: bool = False,
) -> None:
    verify_archive = not fault and not restart and not process_failure
    dsn = idle_archive_dsn() if verify_archive else os.environ["M004_APP_ASYNC_DSN"]
    database = Database(DatabaseSettings(dsn, pool_size=1, max_overflow=0))
    update = PgLeaseStore.update
    source = _flv(12)
    store = Mock(spec=PlatformCredentialStore)
    store.active = AsyncMock(
        return_value=ActiveCredential(platform, uuid4(), "fixture", b"fixture", "VALID", None)
    )
    store.record_check = AsyncMock(return_value=True)
    store.decrypt.return_value = b"fixture"
    identity = Mock(spec=IdentityAdapter)
    identity.verify = AsyncMock(return_value=Verdict.VALID)
    sessions = PlatformSessions(store, identity)
    lease = await sessions.acquire(platform)
    douyin = platform == "douyin"
    creator = Creator(id=uuid4(), name="自动录制测试")
    account = PlatformAccount(
        id=uuid4(),
        creator_id=creator.id,
        platform=platform,
        external_uid=str(creator.id.int),
        room_id=None if douyin else "123",
        web_rid="123" if douyin else None,
        platform_user_id="12345" if douyin else None,
        room_binding_state="VERIFIED",
        live_enabled=True,
    )
    cursor = MonitorCursor(account_id=account.id, kind="live", state="LIVE", cursor_data={})
    flv_recovered = False
    alternate_requested = asyncio.Event()
    try:
        async with database.session_factory.begin() as db:
            db.add(creator)
            await db.flush()
            db.add(account)
            await db.flush()
            db.add(cursor)
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("finintel.auth.bili_media.relay", new_callable=AsyncMock) as relay,
            patch("finintel.auth.hls_media.fetch_hls", new_callable=AsyncMock) as hls_fetch,
            # 既有合成流没有持续监控；专项场景会在 EOF 后更新真实临时库游标。
            patch(
                "finintel.recording.bili_trial.EOF_RECHECK_SECONDS",
                8.0 if fault == "clean_eof" else 0.3 if fault == "clean_eof_slow" else 0.0,
            ),
        ):
            path = Path(directory) / "media.sock"
            if fault.startswith("hls_"):
                media = Path(directory) / "fixture-hls"
                media.mkdir()
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "flv",
                        "-i",
                        "pipe:0",
                        "-c",
                        "copy",
                        "-f",
                        "hls",
                        "-hls_time",
                        "3",
                        "-hls_list_size",
                        "0",
                        "-hls_segment_type",
                        "mpegts"
                        if fault
                        in (
                            "hls_switch",
                            "hls_refresh",
                            "hls_reopen",
                            "hls_retry_flv",
                            "hls_fresh_flv",
                            "hls_no_media",
                            "hls_repeated",
                        )
                        else fault.removeprefix("hls_"),
                        str(media / "index.m3u8"),
                    ],
                    input=source,
                    check=True,
                    timeout=15,
                )

                failures = 0
                playlists = 0
                closed = False
                media_sequence = 0
                failed_part = sorted(media.glob("*.ts"))[1] if fault == "hls_refresh" else None

                async def serve_hls(
                    url: str,
                    resolve: Resolver,
                    room: str,
                    source_platform: Platform,
                    *,
                    short_segment: bool = False,
                ) -> tuple[int, str, bytes]:
                    nonlocal failures, playlists, closed
                    assert source_platform == platform
                    assert room == "123"
                    resource = media / Path(urlsplit(url).path).name
                    if fault == "hls_reopen" and resource.suffix == ".m3u8":
                        assert relay.await_count >= 1
                        playlists += 1
                        if playlists == 1:
                            # 初次仅发布第一片。下次挂起，原连接释放后才返回完整清单。
                            listing = resource.read_bytes()
                            return 200, url, listing[: listing.index(b".ts\n") + 4]
                        if playlists == 2:
                            try:
                                await asyncio.Event().wait()
                            finally:
                                closed = True
                        assert closed
                    if fault == "hls_no_media" and resource.suffix == ".ts":
                        return 503, url, b""
                    if fault == "hls_repeated" and resource.suffix == ".m3u8":
                        if url.endswith("fixture=0"):
                            return 503, url, b""
                        return (
                            200,
                            url,
                            resource.read_bytes().replace(
                                b"#EXT-X-MEDIA-SEQUENCE:0",
                                f"#EXT-X-MEDIA-SEQUENCE:{media_sequence}".encode(),
                            ),
                        )
                    if resource == failed_part and failures < 3:
                        failures += 1
                        return 503, url, b""
                    return 200, url, resource.read_bytes()

                hls_fetch.side_effect = serve_hls

            stalled_upstream = asyncio.Event()

            async def send(
                url: str, resolve: object, writer: asyncio.StreamWriter, **kwargs: object
            ) -> None:
                assert kwargs["room"] == "123"
                assert kwargs["continuous"]
                assert kwargs.get("platform", "bilibili") == platform
                if fault == "enter_review":
                    assert url == "https://pull-cold-f5.douyincdn.com/live/test.flv?fixture=1"
                if (
                    fault in ("hls_switch", "config_change", "config_transfer")
                    and relay.await_count == 1
                ):
                    writer.write(b"200\n" + source[: len(source) * 2 // 3])
                elif fault == "config_transfer" and relay.await_count == 2:
                    # 改变 AVC 配置标签的合成偏移，编码正文不动。保持第二个出口直至新代接管。
                    changed = bytearray(source)
                    pos = int.from_bytes(source[5:9]) + 4
                    while pos < len(source):
                        size = int.from_bytes(source[pos + 1 : pos + 4])
                        if source[pos] == 9 and size > 5 and source[pos + 12] == 0:
                            changed[pos + 15] ^= 1
                            break
                        pos += size + 15
                    else:
                        raise AssertionError("测试流缺少 AVC 配置")
                    writer.write(b"200\n" + changed)
                    await writer.drain()
                    async with asyncio.timeout(10):
                        while True:
                            async with database.session() as db:
                                new = await db.scalar(
                                    select(RecordingRun).where(
                                        RecordingRun.session_id == session_id,
                                        RecordingRun.run_no == 2,
                                    )
                                )
                                if new and new.process_info.get("reused_connection"):
                                    break
                            await asyncio.sleep(0.05)
                elif fault == "config_change" and relay.await_count == 2:
                    # 第二条连接只带变化的 AAC 配置，不允许拼入旧流。新运行重新拉流。
                    pos = int.from_bytes(source[5:9]) + 4
                    while pos < len(source):
                        size = int.from_bytes(source[pos + 1 : pos + 4])
                        if source[pos] == 8 and size > 2 and source[pos + 12] == 0:
                            changed = bytearray(source[: pos + 15 + size])
                            changed[pos + 13] ^= 1
                            writer.write(b"200\n" + changed)
                            break
                        pos += size + 15
                    else:
                        raise AssertionError("测试流缺少 AAC 配置")
                elif fault == "hls_reopen":
                    writer.write(b"503\nDNS_TEMPORARY_FAILURE\n")
                elif fault == "hls_repeated":
                    writer.write(
                        b"200\n" + source if relay.await_count == 9 else b"503\nHTTP_RESET\n"
                    )
                elif (fault in ("hls_retry_flv", "hls_no_media") and flv_recovered) or (
                    fault in ("hls_fresh_flv", "fresh_flv_only", "fresh_flv_overlap")
                    and url.endswith("fixture=2")
                ):
                    writer.write(b"200\n" + source)
                elif fault in ("fresh_flv_overlap", "fresh_flv_rejected") and url.endswith(
                    "fixture=3"
                ):
                    await asyncio.wait_for(alternate_requested.wait(), timeout=3)
                    writer.write(b"200\n" + source if fault == "fresh_flv_rejected" else b"503\n")
                elif fault == "mixed_start":
                    writer.write(b"200\n" + source if flv_recovered else b"503\n")
                elif fault.startswith("hls_") or fault in (
                    "fresh_flv_only",
                    "fresh_flv_overlap",
                    "fresh_flv_rejected",
                ):
                    writer.write(b"503\n")
                elif fault in ("offline_drain", "stale_drain"):
                    writer.write(b"200\n" + source[: len(source) // 2])
                    await writer.drain()
                    # 等已接收媒体的检查点提交，确保预检及正式录制已经开始。
                    async with asyncio.timeout(8):
                        while True:
                            async with database.session_factory.begin() as db:
                                run = await db.scalar(
                                    select(RecordingRun)
                                    .where(RecordingRun.session_id == session_id)
                                    .order_by(RecordingRun.run_no.desc())
                                )
                                if run and run.process_info.get("input_checkpoint"):
                                    current = await db.get(MonitorCursor, cursor.id)
                                    assert current
                                    if fault == "stale_drain":
                                        current.state = "UNKNOWN"
                                        current.last_success_at = datetime.now(UTC) - timedelta(
                                            seconds=120
                                        )
                                        current.cursor_data = {
                                            **current.cursor_data,
                                            "reason": "ERROR",
                                            "diagnostic": "OFFLINE_UNCONFIRMED",
                                        }
                                    else:
                                        current.state = "OFFLINE"
                                        current.last_success_at = datetime.now(UTC)
                                        current.cursor_data = {
                                            **current.cursor_data,
                                            "offline_since": current.last_success_at.isoformat(),
                                        }
                                    break
                            await asyncio.sleep(0.05)
                    # 触发一次进流守卫，仍应接收后半段而非因单次 OFFLINE 丢弃。
                    await asyncio.sleep(2.1)
                    writer.write(source[len(source) // 2 :])
                elif fault in ("midstream_cut", "media_stall") and relay.await_count == 1:
                    writer.write(b"200\n" + source[: len(source) * 2 // 3])
                    if fault == "media_stall":
                        await writer.drain()
                        # 连接保持打开直到采集器主动关闭。出口必须取消旧上游并释放同场槽位。
                        stalled_upstream.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            stalled_upstream.clear()
                elif fault in ("midstream_cut", "media_stall"):
                    writer.write(b"200\n" + source)
                elif fault == "precheck_retry" and relay.await_count == 1:
                    writer.write(b"503\nHTTP_RESET\n")
                elif fault == "precheck_retry":
                    writer.write(b"200\n" + source)
                elif fault == "partial_header" and relay.await_count == 1:
                    writer.write(b"200\nFL")
                elif fault == "partial_status" and relay.await_count == 1:
                    writer.write(b"20")
                elif (
                    (fault == "network" and relay.await_count == 1)
                    or (fault == "orphan_network" and relay.await_count == 2)
                    or fault == "limit"
                ):
                    writer.write(b"503\n")
                elif (fault == "learned_bili_route" and "test.media.example" in url) or (
                    fault in ("not_found", "cdn", "backup") and relay.await_count == 1
                ):
                    writer.write(b"404\n")
                elif fault == "backup" and relay.await_count == 2:
                    writer.write(b"503\n")
                elif (
                    fault in ("review", "douyin_redirect_review", "douyin_redirect_next")
                    and relay.await_count == 1
                ):
                    writer.write(b"302\n")
                elif fault in ("redirect", "denied"):
                    writer.write(b"302\n" if fault == "redirect" else b"403\n")
                else:
                    writer.write(b"200\n" + source)
                await writer.drain()
                if fault in ("clean_eof", "clean_eof_slow") and relay.await_count == 2:
                    # 已核验第二连接且写入全部素材，随后确认为真正下播。
                    async with asyncio.timeout(5):
                        while True:
                            async with database.session_factory.begin() as db:
                                run = await db.scalar(
                                    select(RecordingRun)
                                    .where(RecordingRun.session_id == session_id)
                                    .order_by(RecordingRun.run_no.desc())
                                )
                                if run and run.process_info.get("stream_reconnect_count") == 1:
                                    current = await db.get(MonitorCursor, cursor.id)
                                    assert current
                                    current.state = "OFFLINE"
                                    current.last_success_at = datetime.now(UTC)
                                    current.cursor_data = {
                                        **current.cursor_data,
                                        "offline_since": current.last_success_at.isoformat(),
                                    }
                                    break
                            await asyncio.sleep(0.02)

            relay.side_effect = send

            def relayed_queries() -> list[str]:
                return [urlsplit(call.args[0]).query for call in relay.await_args_list]

            read = AsyncMock()
            backup = AsyncMock(
                return_value={
                    "code": 0,
                    "data": {
                        "durl": [
                            {"url": "https://test.media.example/test.flv?fixture=1"},
                            {"url": "https://spare.example/test.flv?fixture=3"},
                        ]
                    },
                }
            )
            failed_id = uuid4() if restart else None
            reflow = AsyncMock()
            recorder = AutoRecorder(
                database,
                sessions,
                read,
                root,
                path,
                platform,
                failed_id,
                defer_archive=fault in ("hls_switch", "config_change", "config_transfer"),
                backup=backup
                if fault in ("cdn", "backup", "denied", "redirect", "learned_bili_route")
                else None,
                reflow=reflow
                if fault
                in ("reflow_ready", "reflow_fallback", "monitor_reflow_hint", "monitor_enter_hint")
                else None,
            )
            async with await serve_media(
                path, AsyncMock(), None, platform=platform, continuous=True
            ):
                for n in (1, 2):
                    single = str(900 + n) if douyin else None
                    async with database.session_factory.begin() as db:
                        now = datetime.now(UTC)
                        current = await db.get(MonitorCursor, cursor.id)
                        assert current
                        data = await observe_session(
                            db, creator, account, current, Observation("LIVE", single, "123"), now
                        )
                        session_id = UUID(str(data["session_id"]))
                        current.state = "LIVE"
                        current.cursor_data = {
                            **data,
                            "last_known": "LIVE",
                            "revision": account.room_binding_revision,
                            "provider_room_id": single,
                            "checked": now.isoformat(),
                        }
                        current.last_success_at = now
                        if fault and fault != "monitor_bili_hint" and n == 1:
                            live = await db.get(LiveSession, session_id)
                            assert live
                            live.clock_origin_at = now - timedelta(seconds=60)
                        if failed_id and n == 1:
                            live = await db.get(LiveSession, session_id)
                            assert live
                            live.clock_origin_at = now - timedelta(seconds=10)
                            db.add(
                                RecordingRun(
                                    id=failed_id,
                                    session_id=session_id,
                                    run_no=1,
                                    fence=1,
                                    state="FAILED",
                                    started_at=now - timedelta(seconds=9),
                                    ended_at=now,
                                    process_info={
                                        "synthetic": False,
                                        "continuous": True,
                                        "media_started": True,
                                        "media_requested": True,
                                        "stop_reason": "FAILURE",
                                    },
                                )
                            )
                            db.add(
                                RecordingLease(
                                    session_id=session_id,
                                    creator_id=creator.id,
                                    account_id=account.id,
                                    owner_id=str(failed_id),
                                    fence=1,
                                    expires_at=now,
                                    heartbeat_at=now,
                                )
                            )
                            failed_folder = root / failed_id.hex
                            failed_folder.mkdir()
                            (failed_folder / "video-000000.mkv").write_bytes(b"unsealed")
                    if douyin:
                        room: _DouyinRoom = {
                            "id_str": single,
                            "owner": {"sec_uid": account.external_uid},
                            "status": 2,
                            "stream_url": {
                                "flv_pull_url": {
                                    "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1",
                                    "HD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=2",
                                }
                            },
                        }
                        if fault == "douyin_redirect_review":
                            room["stream_url"] = {
                                "flv_pull_url": {
                                    "SD1": "https://a.edge.example/live/a.flv?fixture=1"
                                }
                            }
                        if fault == "precheck_retry":
                            room["stream_url"] = {
                                "flv_pull_url": {
                                    "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                                }
                            }
                        if fault in ("enter", "partial_header", "partial_status", "enter_conflict"):
                            if fault != "enter_conflict":
                                del room["owner"]
                            user = {
                                "sec_uid": "different"
                                if fault == "enter_conflict"
                                else account.external_uid
                            }
                            read.return_value = {
                                "status_code": 0,
                                "data": {"user": user, "data": [room]},
                            }
                        else:
                            read.return_value = {"status_code": 0, "data": {"data": [room]}}
                    else:
                        codec = {
                            "codec_name": "avc",
                            "current_qn": 80,
                            "drm": False,
                            "base_url": "/test.flv?",
                            "url_info": [
                                {"host": "https://test.media.example", "extra": "fixture=1"}
                            ],
                        }
                        if fault in (
                            "cdn",
                            "backup",
                            "denied",
                            "redirect",
                            "partial_header",
                            "partial_status",
                        ):
                            codec["url_info"] = [
                                {"host": "https://test.media.example", "extra": "fixture=1"},
                                {"host": "https://edge.example", "extra": "fixture=2"},
                            ]
                        stream = {
                            "protocol_name": "http_stream",
                            "format": [{"format_name": "flv", "codec": [codec]}],
                        }
                        read.return_value = {
                            "code": 0,
                            "data": {
                                "live_status": 1,
                                "uid": account.external_uid,
                                "room_id": "123",
                                "is_locked": False,
                                "is_hidden": False,
                                "encrypted": False,
                                "playurl_info": {"playurl": {"stream": [stream]}},
                            },
                        }
                    if fault.startswith("hls_"):
                        if douyin:
                            room["stream_url"]["hls_pull_url_map"] = {
                                "SD1": "https://pull-flv-f26.douyinliving.com/index.m3u8?fixture=1"
                            }
                        else:
                            read.return_value["data"]["playurl_info"]["playurl"]["stream"].append(
                                {
                                    "protocol_name": "http_hls",
                                    "format": [
                                        {
                                            "format_name": "fmp4" if fault == "hls_fmp4" else "ts",
                                            "codec": [{**codec, "base_url": "/index.m3u8?"}],
                                        }
                                    ],
                                }
                            )
                    if fault in (
                        "hls_fresh_flv",
                        "fresh_flv_only",
                        "fresh_flv_overlap",
                        "fresh_flv_rejected",
                        "mixed_start",
                    ):
                        if fault == "mixed_start":
                            room["stream_url"]["hls_pull_url_map"] = {
                                "SD1": "https://pull-flv-f26.douyinliving.com/index.m3u8?fixture=1"
                            }
                            hls_fetch.return_value = (503, "", b"")
                        primary: _DouyinRoom = {
                            **room,
                            "stream_url": {
                                **room["stream_url"],
                                "flv_pull_url": {
                                    "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                                },
                            },
                        }
                        if fault in ("fresh_flv_overlap", "fresh_flv_rejected"):
                            # 备用请求只在首候选失败后并发发起，等待它的线路必须排在第二。
                            primary["stream_url"]["flv_pull_url"]["SD2"] = (
                                "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=3"
                            )

                            async def refreshed(*_args: object) -> object:
                                alternate_requested.set()
                                if fault == "fresh_flv_rejected":
                                    raise EnterUnavailable("ENTER_MISMATCH")
                                return read.return_value

                            read.side_effect = refreshed
                        recorder.prime_reflow(
                            session_id, {"status_code": 0, "data": {"data": [primary]}}, "enter"
                        )
                        room["stream_url"]["flv_pull_url"] = {
                            "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=2"
                        }
                    if fault == "monitor_bili_hint":
                        recorder.prime_reflow(session_id, read.return_value, "bili_play_info")
                    if fault in (
                        "reflow_ready",
                        "reflow_fallback",
                        "monitor_reflow_hint",
                        "monitor_enter_hint",
                    ):
                        # 真实事故：状态监控与 reflow 已确认本场 LIVE 且有媒体，
                        # web/enter 仍短暂返回 status=4。录制应直接使用 reflow 候选。
                        reflow_payload: dict[str, object] = {
                            "status_code": 0,
                            "data": {
                                "room": {
                                    **room,
                                    "owner": {
                                        **room["owner"],
                                        "web_rid": account.web_rid,
                                    },
                                }
                            },
                        }
                        if fault in ("reflow_ready", "monitor_reflow_hint", "monitor_enter_hint"):
                            reflow.return_value = reflow_payload
                            read.return_value = {
                                "status_code": 0,
                                "data": {"data": [{**room, "status": 4}]},
                            }
                        else:
                            # reflow 尚未就绪时必须保留既有 web/enter 回退，不能把
                            # 只有一个官方接口未就绪误判为永久失败。
                            reflow.return_value = {
                                "status_code": 0,
                                "data": {"room": {**room, "status": 4}},
                            }
                        if fault in ("monitor_reflow_hint", "monitor_enter_hint"):
                            if fault == "monitor_enter_hint":
                                hint = {
                                    "status_code": 0,
                                    "data": {
                                        "user": {"sec_uid": account.external_uid},
                                        "data": [
                                            {
                                                **room,
                                                "owner": {
                                                    **room["owner"],
                                                    "web_rid": account.web_rid,
                                                },
                                            }
                                        ],
                                    },
                                }
                                recorder.prime_reflow(session_id, hint, "enter")
                            else:
                                recorder.prime_reflow(session_id, reflow_payload)
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            history = (
                                await db.scalars(
                                    select(RecordingRun).where(
                                        RecordingRun.session_id == session_id
                                    )
                                )
                            ).all()
                            assert len(history) == 1
                            assert history[0].state == "STOPPED"
                            assert history[0].process_info["media_source"] == "DOUYIN"
                            assert history[0].process_info["media_requested"] is True
                            assert "douyin_enter_failure" not in history[0].process_info
                            if fault == "reflow_fallback":
                                assert (
                                    history[0].process_info["douyin_reflow_failure"]
                                    == "REFLOW_NOT_LIVE"
                                )
                            else:
                                assert "douyin_reflow_failure" not in history[0].process_info
                            assert await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == history[0].id)
                            )
                        hint_only = fault in ("monitor_reflow_hint", "monitor_enter_hint")
                        assert reflow.await_count == (0 if hint_only else 1)
                        assert read.await_count == (
                            0 if hint_only else 1 if fault == "reflow_fallback" else 0
                        )
                        assert relay.await_count == 1
                        return
                    if fault == "precheck_retry":
                        if platform == "douyin":
                            room = read.return_value["data"]["data"][0]
                            recorder.prime_reflow(
                                session_id,
                                {
                                    "status_code": 0,
                                    "data": {
                                        "room": {
                                            **room,
                                            "owner": {
                                                **room["owner"],
                                                "web_rid": account.web_rid,
                                            },
                                        }
                                    },
                                },
                            )
                        else:
                            recorder.prime_reflow(session_id, read.return_value, "bili_play_info")
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            history = (
                                await db.scalars(
                                    select(RecordingRun).where(
                                        RecordingRun.session_id == session_id
                                    )
                                )
                            ).all()
                            assert len(history) == 1
                            assert history[0].state == "STOPPED"
                            info = history[0].process_info
                            assert info["last_candidate_failure"].endswith(":FLV:HTTP_RESET")
                            assert info["last_candidate_elapsed_ms"] >= 0
                            assert "fixture=" not in str(info)
                            assert history[0].process_info["precheck_retry_count"] == 1
                            assert history[0].process_info["precheck_recovered"] is True
                            assert history[0].process_info["media_attempts"] == 2
                            assert await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == history[0].id)
                            )
                        # 双平台缓存只消费一次；抖音先复核备用 enter，再刷新签名。
                        # 保持同一个录制运行，不落成失败运行。
                        assert read.await_count == (2 if platform == "douyin" else 1)
                        assert relay.await_count == 2
                        return
                    if fault in ("hls_switch", "config_change", "config_transfer"):
                        from finintel.recording.deferred_archive import finalize_deferred

                        await recorder(account, lease, session_id)
                        async with database.session_factory.begin() as db:
                            previous = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert previous
                            expected_protocol = "HLS" if fault == "hls_switch" else "FLV"
                            assert previous.process_info["next_input_protocol"] == expected_protocol
                            if fault == "config_change":
                                assert (
                                    previous.process_info["source_config_changed_track"] == "audio"
                                )
                                assert previous.process_info["input_capture"]
                            prior_id = previous.id
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            current.last_success_at = datetime.now(UTC)
                            current.cursor_data = {
                                **current.cursor_data,
                                "checked": current.last_success_at.isoformat(),
                            }
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            history = list(
                                (
                                    await db.scalars(
                                        select(RecordingRun)
                                        .where(RecordingRun.session_id == session_id)
                                        .order_by(RecordingRun.run_no)
                                    )
                                ).all()
                            )
                            assert len(history) == 2
                            assert history[1].process_info["input_protocol"] == expected_protocol
                            if fault == "config_transfer":
                                assert (
                                    previous.process_info["source_config_changed_track"] == "video"
                                )
                                assert history[1].process_info["reused_connection"] is True
                                assert relay.await_count == 2
                            second_id = history[1].id
                        await finalize_deferred(database, root, prior_id)
                        await finalize_deferred(database, root, second_id)
                        async with database.session() as db:
                            first_run = await db.get(RecordingRun, prior_id)
                            second_run = await db.get(RecordingRun, second_id)
                            assert first_run
                            assert second_run
                            assert first_run.process_info["manifest"] == "manifest.json"
                            assert second_run.process_info["manifest"] == "manifest.json"
                            assert (
                                first_run.process_info["last_end_ms"]
                                <= second_run.process_info["start_ms"]
                            )
                        index = await playback_index(database, session_id)
                        assert sum(item.kind == "VIDEO" for item in index.items) >= 2
                        return
                    if fault == "hls_no_media":
                        await recorder(account, lease, session_id)
                        async with database.session_factory.begin() as db:
                            failed = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert failed
                            assert failed.state == "FAILED"
                            assert failed.process_info["stop_reason"] == "PRECHECK"
                            assert failed.process_info["media_failure"] == "NETWORK"
                            assert failed.process_info["last_candidate_failure"].endswith(
                                ":FIRST_SEGMENT_FAILED"
                            )
                            assert not any(
                                k in failed.process_info
                                for k in ("pid", "input_capture", "media_started")
                            )
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            current.last_success_at = datetime.now(UTC)
                            current.cursor_data = {
                                **current.cursor_data,
                                "checked": current.last_success_at.isoformat(),
                            }
                        flv_recovered = True
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            resumed = await db.scalar(
                                select(RecordingRun).where(
                                    RecordingRun.session_id == session_id, RecordingRun.run_no == 2
                                )
                            )
                            assert resumed
                            assert resumed.state == "STOPPED"
                            assert resumed.process_info["input_protocol"] == "FLV"
                            assert resumed.process_info["input_capture"]["size"] > 0
                        return
                    if fault == "hls_repeated":
                        # 上场顺序，前三轮各 2、1、4 条 FLV 失败，第四轮第二条恢复。
                        async def interrupted(
                            self: HlsInput,
                            guard: FeedGuard,
                            *,
                            prior: HlsInput | None = None,
                            original: Callable[..., AsyncGenerator[bytes, None]] = HlsInput.chunks,
                        ) -> AsyncGenerator[bytes, None]:
                            async for piece in original(self, guard, prior=prior):
                                yield piece
                            # 备用房间信息临时超时，不能覆盖真实媒体超时或使同场永久停录。
                            assert self.warn
                            called = asyncio.Event()

                            def timeout(*_args: object) -> Never:
                                called.set()
                                raise PollTemporary("NAV_TIMEOUT")

                            read.side_effect = timeout
                            try:
                                # 请求返回早于诊断事务提交。确认真实写入后再模拟恢复，
                                # 避免 recovered() 取消尚未提交的预取，误报诊断丢失。
                                saved = asyncio.Event()

                                async def observe_update(
                                    target: PgLeaseStore,
                                    ticket: Ticket,
                                    changes: dict[str, object],
                                    *,
                                    terminal: str | None = None,
                                ) -> None:
                                    await update(target, ticket, changes, terminal=terminal)
                                    if (
                                        changes.get("douyin_alternate_enter_failure")
                                        == "NAV_TIMEOUT"
                                    ):
                                        saved.set()

                                with patch.object(PgLeaseStore, "update", new=observe_update):
                                    self.warn()
                                    await asyncio.wait_for(called.wait(), timeout=3)
                                    await asyncio.wait_for(saved.wait(), timeout=3)
                                assert self.recovered
                                await self.recovered()
                            finally:
                                read.side_effect = None
                            raise MediaStalled("HLS_MEDIA_STALLED")

                        with patch.object(HlsInput, "chunks", interrupted):
                            for run_no, count in enumerate((2, 1, 4, 2), 1):
                                qualities = ("ORIGIN", "HD1", "SD1", "SD2")
                                room["stream_url"]["flv_pull_url"] = {
                                    quality: f"https://pull-flv-f26.douyinliving.com/live/test.flv?fixture={k}"
                                    for k, quality in enumerate(qualities[:count])
                                }
                                hls_map = room["stream_url"]["hls_pull_url_map"]
                                if run_no == 1:
                                    hls_map["ORIGIN"] = hls_map["SD1"].replace(
                                        "fixture=1", "fixture=0"
                                    )
                                else:
                                    hls_map.pop("ORIGIN", None)
                                await recorder(account, lease, session_id)
                                async with database.session_factory.begin() as db:
                                    run = await db.scalar(
                                        select(RecordingRun).where(
                                            RecordingRun.session_id == session_id,
                                            RecordingRun.run_no == run_no,
                                        )
                                    )
                                    assert run
                                    assert run.state == "STOPPED"
                                    info = run.process_info
                                    assert info["input_capture"]["size"] > 0
                                    assert info["flv_attempts"] == count
                                    if run_no < 4:
                                        assert info["input_protocol"] == "HLS"
                                        assert info["stop_reason"] == "TIMEOUT"
                                        assert info["hls_attempts"] == (2 if run_no == 1 else 1)
                                        assert (
                                            info["douyin_alternate_enter_failure"] == "NAV_TIMEOUT"
                                        )
                                        assert "douyin_enter_failure" not in info
                                        assert (
                                            info["hls_boundary"]["first_sequence"] == media_sequence
                                        )
                                        media_sequence = info["hls_boundary"]["next_sequence"]
                                    else:
                                        assert info["input_protocol"] == "FLV"
                                        assert info["hls_attempts"] == 0
                                    current = await db.get(MonitorCursor, cursor.id)
                                    assert current
                                    current.last_success_at = datetime.now(UTC)
                                    current.cursor_data = {
                                        **current.cursor_data,
                                        "checked": current.last_success_at.isoformat(),
                                    }
                        assert relay.await_count == 9
                        return
                    if fault == "hls_retry_flv":

                        async def stalled(
                            self: HlsInput,
                            guard: FeedGuard,
                            *,
                            prior: HlsInput | None = None,
                            original: Callable[..., AsyncGenerator[bytes, None]] = HlsInput.chunks,
                        ) -> AsyncGenerator[bytes, None]:
                            async for piece in original(self, guard, prior=prior):
                                yield piece
                            assert self.warn
                            connections = relay.await_count
                            requested = asyncio.Event()

                            def refreshed(*_args: object) -> object:
                                requested.set()
                                return read.return_value

                            read.side_effect = refreshed
                            self.warn()
                            await asyncio.wait_for(requested.wait(), timeout=3)
                            await asyncio.sleep(0.1)
                            assert relay.await_count == connections
                            raise MediaStalled("HLS_MEDIA_STALLED")

                        with patch.object(HlsInput, "chunks", stalled):
                            await recorder(account, lease, session_id)
                        async with database.session_factory.begin() as db:
                            previous = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert previous
                            assert previous.state == "STOPPED"
                            assert previous.process_info["input_protocol"] == "HLS"
                            assert previous.process_info["stop_reason"] == "TIMEOUT"
                            assert previous.process_info["next_input_protocol"] == "FLV"
                            assert previous.process_info["flv_standby_ready"] is True
                            assert "fixture=" not in str(previous.process_info)
                            # 模拟历史已持久化的 HLS 自身错误偏好，升级后也不能继续锁定 HLS。
                            previous.process_info = {
                                **previous.process_info,
                                "next_input_protocol": "HLS",
                            }
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            current.last_success_at = datetime.now(UTC)
                            current.cursor_data = {
                                **current.cursor_data,
                                "checked": current.last_success_at.isoformat(),
                            }
                        flv_recovered = True
                        hls_calls, prepared_reads = hls_fetch.await_count, read.await_count
                        await recorder(account, lease, session_id)
                        assert read.await_count == prepared_reads
                        async with database.session() as db:
                            history = list(
                                await db.scalars(
                                    select(RecordingRun)
                                    .where(RecordingRun.session_id == session_id)
                                    .order_by(RecordingRun.run_no)
                                )
                            )
                            assert len(history) == 2
                            assert history[1].state == "STOPPED"
                            assert history[1].process_info["input_protocol"] == "FLV"
                            assert (
                                history[1].process_info["last_end_ms"]
                                > history[1].process_info["start_ms"]
                            )
                        assert hls_fetch.await_count == hls_calls
                        return
                    if fault == "mixed_start":
                        valid = read.return_value
                        read.return_value = {
                            "status_code": 0,
                            "data": {"data": [{**room, "status": 4}]},
                        }
                        await recorder(account, lease, session_id)
                        async with database.session_factory.begin() as db:
                            failed = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert failed
                            assert failed.state == "FAILED"
                            assert failed.process_info["media_failure"] == "NETWORK"
                            assert (
                                failed.process_info["douyin_alternate_enter_failure"]
                                == "ENTER_NOT_LIVE"
                            )
                            assert failed.process_info["douyin_enter_failure"] == "ENTER_NOT_LIVE"
                            assert failed.process_info["flv_attempts"] == 1
                            assert failed.process_info["hls_attempts"] == 1
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            current.last_success_at = datetime.now(UTC)
                            current.cursor_data = {
                                **current.cursor_data,
                                "checked": current.last_success_at.isoformat(),
                            }
                        read.return_value = valid
                        flv_recovered = True
                        hls_calls = hls_fetch.await_count
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            history = list(
                                await db.scalars(
                                    select(RecordingRun)
                                    .where(RecordingRun.session_id == session_id)
                                    .order_by(RecordingRun.run_no)
                                )
                            )
                            assert len(history) == 2
                            assert history[1].state == "STOPPED"
                            assert history[1].process_info["input_protocol"] == "FLV"
                            assert (
                                history[1].process_info["last_end_ms"]
                                > history[1].process_info["start_ms"]
                            )
                            assert await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == history[1].id)
                            )
                        assert hls_fetch.await_count == hls_calls
                        assert (await playback_index(database, session_id)).items[0].kind == "VIDEO"
                        return
                    if fault == "fresh_flv_rejected":
                        await recorder(account, lease, session_id)
                        assert relayed_queries() == ["fixture=1", "fixture=3"]
                        async with database.session() as db:
                            failed = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert failed
                            assert failed.state == "FAILED"
                            assert failed.process_info["douyin_enter_failure"] == "ENTER_MISMATCH"
                            assert failed.process_info["precheck_terminal"] == "ENTER_MISMATCH"
                            assert "media_started" not in failed.process_info
                            assert not await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == failed.id)
                            )
                        return
                    if fault in ("hls_fresh_flv", "fresh_flv_only", "fresh_flv_overlap"):
                        await recorder(account, lease, session_id)
                        if fault == "fresh_flv_overlap":
                            assert relayed_queries() == ["fixture=1", "fixture=3", "fixture=2"]
                        async with database.session() as db:
                            actual = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert actual
                            assert actual.state == "STOPPED"
                            assert actual.process_info["input_protocol"] == "FLV"
                        assert read.await_count >= 1
                        assert hls_fetch.await_count == 0
                        return
                    if fault.startswith("hls_"):
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            run = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert run
                            assert run.state == "STOPPED"
                            assert run.process_info["input_protocol"] == "HLS"
                            proof = run.process_info["input_capture"]
                            assert proof["format"] == ("mp4" if fault == "hls_fmp4" else "mpegts")
                            assert (root / run.id.hex / proof["name"]).stat().st_size == proof[
                                "size"
                            ]
                            assert run.process_info["last_end_ms"] >= 11000
                            if fault == "hls_reopen":
                                assert playlists == 3
                                assert closed
                                assert run.process_info["last_candidate_failure"].endswith(
                                    ":FLV:DNS_TEMPORARY_FAILURE"
                                )
                                assert run.process_info["hls_playlist_retries"] == 1
                                assert "hls_failure" not in run.process_info
                                ordered = [
                                    media / line
                                    for line in (media / "index.m3u8").read_text().splitlines()
                                    if line.endswith(".ts")
                                ]
                                assert len(ordered) > 1
                                assert (root / run.id.hex / proof["name"]).read_bytes() == b"".join(
                                    part.read_bytes() for part in ordered
                                )
                            if fault == "hls_refresh":
                                assert failures == 3
                                assert run.process_info["stream_reconnect_count"] == 1
                                assert read.await_count >= 2
                                assert proof["size"] == sum(
                                    p.stat().st_size for p in media.glob("*.ts")
                                )
                        index = await playback_index(database, session_id)
                        assert any(item.kind == "VIDEO" for item in index.items)
                        assert relay.await_count >= 1
                        assert hls_fetch.await_count >= 2
                        return
                    if fault in ("offline_drain", "stale_drain"):
                        await recorder(account, lease, session_id)
                        async with database.session() as db:
                            run = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert run
                            assert run.state == "STOPPED"
                            assert run.process_info["stop_reason"] == (
                                "OFFLINE" if fault == "offline_drain" else "STATUS_STALE"
                            )
                            assert run.process_info["input_capture"]["size"] == len(source)
                            assert (root / run.id.hex / "capture-input.flv").read_bytes() == source
                        assert relay.await_count == 1
                        return
                    if fault in ("midstream_cut", "clean_eof", "clean_eof_slow", "media_stall"):
                        if fault == "media_stall":

                            async def read_during_stall(*args: object) -> object:
                                if read.await_count == 2:
                                    assert stalled_upstream.is_set(), "官方备用查询应早于关闭旧流"
                                return read.return_value

                            read.side_effect = read_during_stall
                        eof_waiting = asyncio.Event()
                        sample_committed = asyncio.Event()
                        original_live = BiliTrial._live

                        async def observe_eof_wait(
                            trial: BiliTrial,
                            binding: BiliBinding,
                            *,
                            observed_after: datetime | None = None,
                            original_live: Callable[..., Awaitable[bool]] = original_live,
                            eof_waiting: asyncio.Event = eof_waiting,
                            sample_committed: asyncio.Event = sample_committed,
                        ) -> bool:
                            if (
                                fault in ("clean_eof", "clean_eof_slow")
                                and observed_after is not None
                                and not eof_waiting.is_set()
                                and relay.await_count == 1
                            ):
                                # 断流前发出的慢探测在 EOF 后才返回 LIVE。
                                # 保存时间够新，仍须等真正发自 EOF 后的同场复核。
                                async with database.session_factory.begin() as db:
                                    current = await db.get(MonitorCursor, cursor.id)
                                    assert current
                                    current.last_success_at = datetime.now(UTC)
                                    before = observed_after - timedelta(seconds=1)
                                    current.cursor_data = {
                                        **current.cursor_data,
                                        "probe_started_at": before.isoformat(),
                                        "checked": current.last_success_at.isoformat(),
                                    }
                            live = await original_live(
                                trial, binding, observed_after=observed_after
                            )
                            if observed_after is not None and not live and relay.await_count == 1:
                                first_read = not eof_waiting.is_set()
                                eof_waiting.set()
                                # 游标查询读取旧快照，返回结果前同场复核恰好提交。
                                # 基础等待已结束，仍须重读一次已提交的结果。
                                if commit_during_read and first_read:
                                    await sample_committed.wait()
                            return live

                        async def confirm_next_sample(
                            eof_waiting: asyncio.Event = eof_waiting,
                        ) -> None:
                            await eof_waiting.wait()
                            async with database.session_factory.begin() as db:
                                current = await db.get(MonitorCursor, cursor.id)
                                assert current
                                current.last_success_at = datetime.now(UTC)
                                current.cursor_data = {
                                    **current.cursor_data,
                                    "probe_started_at": current.last_success_at.isoformat(),
                                    "checked": current.last_success_at.isoformat(),
                                }

                        if fault in ("clean_eof", "clean_eof_slow"):

                            async def recheck_capture(
                                *args: object, committed: asyncio.Event = sample_committed
                            ) -> None:
                                if fault == "clean_eof_slow":
                                    # 基础等待已结束，复核仍在进行时不得提前封存。
                                    await asyncio.sleep(0.7)
                                await confirm_next_sample()
                                committed.set()

                            recorder.recheck = AsyncMock(side_effect=recheck_capture)
                        stall_checked = asyncio.Event()
                        stall_cancelled = asyncio.Event()
                        if fault == "media_stall":

                            async def check_slow_monitor(
                                *args: object,
                                started: asyncio.Event = stall_checked,
                                cancelled: asyncio.Event = stall_cancelled,
                            ) -> None:
                                started.set()
                                try:
                                    await asyncio.Event().wait()
                                finally:
                                    cancelled.set()

                            recorder.recheck = AsyncMock(side_effect=check_slow_monitor)
                        with patch.object(BiliTrial, "_live", observe_eof_wait):
                            # 慢轮询不能堵住备用连接及后续媒体。捕获退出时必须回收复核。
                            async with asyncio.timeout(30):
                                await recorder(account, lease, session_id)
                        async with database.session() as db:
                            history = (
                                await db.scalars(
                                    select(RecordingRun).where(
                                        RecordingRun.session_id == session_id
                                    )
                                )
                            ).all()
                            assert len(history) == 1
                            assert history[0].state == "STOPPED"
                            assert history[0].process_info["stream_reconnect_count"] == 1
                            assert history[0].process_info["media_attempts"] == 2
                            assert "media_failure" not in history[0].process_info
                            if fault == "media_stall":
                                assert stall_checked.is_set()
                                assert stall_cancelled.is_set()
                                # 第二条连接自然 EOF 时会独立发起新一轮复核。
                                # 录制器在独立事务中重读账号，按主键核对同一账号。
                                checks = cast(AsyncMock, recorder.recheck).await_args_list
                                checked_account, checked_session, checked_at = checks[0].args
                                assert checked_account.id == account.id
                                assert checked_session == session_id
                                assert checked_at == datetime.fromisoformat(
                                    history[0].process_info["media_stall_at"]
                                )
                                assert history[0].process_info["media_stall_count"] == 1
                                assert history[0].process_info["media_prefetch_attempts"] == 1
                                assert history[0].process_info["last_stream_recovery_ms"] >= 0
                                assert history[0].process_info["last_stream_input_gap_ms"] > 0
                                assert history[0].process_info["media_gap_validation"] == "VERIFIED"
                                media_gap = await db.scalar(
                                    select(RecordingGap).where(
                                        RecordingGap.session_id == session_id,
                                        RecordingGap.reason == "MEDIA_DISCONTINUITY",
                                    )
                                )
                                assert media_gap is not None
                            segment = await db.scalar(
                                select(MediaSegment).where(MediaSegment.run_id == history[0].id)
                            )
                            assert segment
                            # 首连接按字节截断时已包含约 8 秒完整媒体，续接完整
                            # 12 秒源后总时长应超过 18 秒，不能只留下第二次连接。
                            assert segment.end_ms - segment.start_ms > 18_000
                        assert relay.await_count == 2
                        if fault in ("clean_eof", "clean_eof_slow"):
                            assert eof_waiting.is_set()
                            assert cast(AsyncMock, recorder.recheck).await_count >= 1
                        if fault == "media_stall":
                            index = await playback_index(database, session_id)
                            assert index.media_gaps
                            assert index.items[0].kind == "VIDEO"
                        return
                    if platform == "bilibili" and fault in ("partial_header", "partial_status"):
                        await recorder(account, lease, session_id)
                        assert relayed_queries() == ["fixture=1", "fixture=2"]
                        async with database.session() as db:
                            history = (
                                await db.scalars(
                                    select(RecordingRun).where(
                                        RecordingRun.session_id == session_id
                                    )
                                )
                            ).all()
                            assert len(history) == 1
                            assert history[0].state == "STOPPED"
                            assert history[0].process_info["media_attempts"] == 2
                            assert "media_failure" not in history[0].process_info
                            assert await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == history[0].id)
                            )
                        assert read.await_count == 1
                        assert relay.await_count == 2
                        return
                    if fault == "slow_processor":
                        from finintel.recording.continuous_processor import Processor

                        start_processor = Processor.start

                        async def slow_start(
                            folder: Path,
                            fds: tuple[int, int],
                            journal: InputJournal,
                            start: Callable[
                                [Path, tuple[int, int], InputJournal], Awaitable[Processor]
                            ] = start_processor,
                        ) -> Processor:
                            async with asyncio.timeout(4):
                                while journal.first_media_at is None:
                                    journal.changed.clear()
                                    await journal.changed.wait()
                            return await start(folder, fds, journal)

                        with patch.object(Processor, "start", new=slow_start):
                            await recorder(account, lease, session_id)
                        async with database.session() as db:
                            run = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert run
                            assert run.state == "STOPPED"
                            assert (
                                run.process_info["input_first_media_at"]
                                <= run.process_info["input_last_media_at"]
                            )
                            assert (
                                run.process_info["input_first_media_at"]
                                >= run.process_info["media_opened_at"]
                            )
                            assert await db.scalar(
                                select(MediaSegment.id).where(MediaSegment.run_id == run.id)
                            )
                        return
                    if fault == "learned_bili_route":
                        await recorder(account, lease, session_id)
                        async with database.session_factory.begin() as db:
                            run = await db.scalar(
                                select(RecordingRun).where(RecordingRun.session_id == session_id)
                            )
                            assert run
                            assert run.state == "STOPPED"
                            assert run.process_info["connected_media_source"] == "PLAY_URL"
                            assert run.process_info["flv_attempts"] == (2 if n == 1 else 1)
                            if n == 1:
                                assert run.process_info["candidate_failures"] == {
                                    "PLAY_INFO:FLV:NOT_FOUND": 1
                                }
                            live = await db.get(LiveSession, session_id)
                            assert live
                            live.ended_at = datetime.now(UTC)
                            live.platform_state = "OFFLINE"
                            live.state = "CLOSED"
                            await notify_session(db, live, live.ended_at)
                        assert relay.await_count == n + 1
                        assert backup.await_count == n
                        continue
                    if fault and n == 1:
                        if fault == "enter_review":
                            entry_room = read.return_value["data"]["data"][0]
                            entry_room["stream_url"] = {}
                        if fault in ("enter_rejected", "enter_limit", "orphan_enter"):
                            temporary = EnterUnavailable("ENTER_NOT_SENT")
                            if fault == "enter_limit":
                                read.side_effect = temporary
                            elif fault == "enter_rejected":
                                read.side_effect = EnterUnavailable("ENTER_MISMATCH")
                            elif fault == "orphan_enter":
                                read.side_effect = [read.return_value, temporary, read.return_value]
                            else:
                                read.side_effect = [temporary, read.return_value]
                        elif fault == "enter":
                            # 新鲜 LIVE 与授权取流页短暂不一致：首轮 read 返回 status≠2，
                            # 下一轮新 LIVE 观测返回正常房间。
                            read.side_effect = [
                                {"status_code": 0, "data": {"data": [{**room, "status": 4}]}},
                                read.return_value,
                            ]

                        async def observe_again(session_id: UUID = session_id) -> None:
                            async with database.session_factory.begin() as db:
                                row = await db.get(MonitorCursor, cursor.id)
                                assert row
                                row.last_success_at = datetime.now(UTC)
                            await AutoRecorder(database, sessions, read, root, path, platform)(
                                account, lease, session_id
                            )

                        if process_failure:
                            # 丢弃最后一次收尾，模拟进程在持久化滚动前缀后消失。

                            async def crash(
                                self: PgLeaseStore,
                                ticket: Ticket,
                                info: dict[str, object],
                                *,
                                terminal: str | None = None,
                            ) -> None:
                                if terminal is None:
                                    await update(self, ticket, info)

                            with (
                                patch.object(RecorderSupervisor, "_record", new=fail_after_prefix),
                                patch.object(PgLeaseStore, "update", new=crash),
                            ):
                                await recorder(account, lease, session_id)
                            await reconcile_expired(database, root)
                            async with database.session_factory.begin() as db:
                                stale = await db.scalar(
                                    select(RecordingLease).where(
                                        RecordingLease.session_id == session_id
                                    )
                                )
                                assert stale
                                stale.heartbeat_at = datetime.now(UTC) - timedelta(seconds=40)
                                stale.expires_at = datetime.now(UTC) - timedelta(seconds=10)
                            with _claim(root, account.id):
                                await reconcile_expired(database, root)
                                async with database.session() as db:
                                    assert (
                                        await db.scalar(
                                            select(RecordingRun.state).where(
                                                RecordingRun.session_id == session_id
                                            )
                                        )
                                        == "RECORDING"
                                    )
                            await reconcile_expired(database, root)
                            await reconcile_expired(database, root)
                        else:
                            await recorder(account, lease, session_id)
                        if fault != "monitor_bili_hint":
                            await recorder(account, lease, session_id)
                        if not fault and not process_failure and not restart:
                            async with database.session() as db:
                                events = (
                                    await db.scalars(
                                        select(DomainEvent)
                                        .where(
                                            DomainEvent.topic == "live.recording.updated",
                                            DomainEvent.object_id == session_id,
                                        )
                                        .order_by(DomainEvent.event_id)
                                    )
                                ).all()
                            # 页面先收到建场事件后，真正开始录制必须立即收到更新；
                            # 否则新场详情会停留在“启动中”直到下一次手工刷新或轮询。
                            assert [event.payload["recording_state"] for event in events] == [
                                "RECORDING",
                                "STOPPED",
                            ]
                        if fault == "monitor_bili_hint":
                            assert read.await_count == 0
                            assert relay.await_count == 1
                            async with database.session() as db:
                                sealed = (
                                    await db.scalars(
                                        select(RecordingRun).where(
                                            RecordingRun.session_id == session_id
                                        )
                                    )
                                ).one()
                                assert sealed.state == "STOPPED"
                                assert sealed.process_info["media_source"] == "PLAY_INFO"
                                assert sealed.process_info["media_requested"] is True
                                assert await db.scalar(
                                    select(MediaSegment.id).where(MediaSegment.run_id == sealed.id)
                                )
                            return
                        if fault in ("cdn", "backup", "douyin_redirect_next"):
                            expected_attempts = 3 if fault == "backup" else 2
                            assert read.await_count == 1
                            assert backup.await_count == int(fault == "backup")
                            assert relay.await_count == expected_attempts
                            async with database.session() as db:
                                sealed = (
                                    await db.scalars(
                                        select(RecordingRun).where(
                                            RecordingRun.session_id == session_id
                                        )
                                    )
                                ).one()
                                assert sealed.state == "STOPPED"
                                assert sealed.process_info["media_attempts"] == expected_attempts
                                assert sealed.process_info["media_source"] == (
                                    "DOUYIN"
                                    if platform == "douyin"
                                    else "PLAY_URL"
                                    if fault == "backup"
                                    else "PLAY_INFO"
                                )
                                assert "fixture=" not in str(sealed.process_info)
                                assert "media_failure" not in sealed.process_info
                                assert await db.scalar(
                                    select(MediaSegment.id).where(MediaSegment.run_id == sealed.id)
                                )
                            return
                        if douyin and fault in (
                            "network",
                            "not_found",
                            "partial_header",
                            "partial_status",
                        ):
                            # 同一官方响应中的首候选临时失败后，应在本轮立即尝试
                            # 下一候选并成功录制，不再等下一次 LIVE 轮询。
                            if fault in ("partial_header", "partial_status"):
                                # 自动录制按画质优先选择 HD1，再切换到 SD1。
                                assert relayed_queries() == ["fixture=2", "fixture=1"]
                            assert relay.await_count == 2
                            assert read.await_count == 1
                            async with database.session() as db:
                                sealed = (
                                    await db.scalars(
                                        select(RecordingRun).where(
                                            RecordingRun.session_id == session_id
                                        )
                                    )
                                ).one()
                                assert sealed.state == "STOPPED"
                                assert sealed.process_info["media_attempts"] == 2
                                assert sealed.process_info["media_source"] == "DOUYIN"
                                assert "media_failure" not in sealed.process_info
                                assert await db.scalar(
                                    select(MediaSegment.id).where(MediaSegment.run_id == sealed.id)
                                )
                            return
                        if fault == "redirect" and platform == "bilibili":
                            # 主接口全部被安全拒绝后，原官方备用接口仍仅返回
                            # 已核验候选；重复的被拒 URL 跳过，只连接新的安全候选。
                            backup.assert_awaited_once()
                        else:
                            backup.assert_not_awaited()
                        rotated_redirect = fault == "redirect"
                        redirect_relays = 3 if platform == "bilibili" else 2
                        assert relay.await_count == (
                            0
                            if fault.startswith("enter")
                            else redirect_relays
                            if rotated_redirect
                            else 2
                            if douyin and fault == "limit"
                            else 1
                        )
                        for _ in range(
                            5
                            if fault
                            in ("limit", "redirect", "denied", "enter_limit", "enter_rejected")
                            else (2 if fault in ("orphan_network", "orphan_enter") else 1)
                        ):
                            if fault == "douyin_redirect_review":
                                async with database.session() as db:
                                    denied_id = await db.scalar(
                                        select(RecordingRun.id).where(
                                            RecordingRun.session_id == session_id
                                        )
                                    )
                                await observe_again()
                                assert relay.await_count == 1
                                with patch.dict(
                                    os.environ, {"AUTO_RECORD_REVIEW_DOUYIN_RUN": str(denied_id)}
                                ):
                                    await observe_again()
                                    await recorder(account, lease, session_id)
                            elif fault == "enter_review":
                                async with database.session_factory.begin() as db:
                                    first = (
                                        await db.scalars(
                                            select(RecordingRun).where(
                                                RecordingRun.session_id == session_id
                                            )
                                        )
                                    ).one()
                                    old = datetime.now(UTC) - timedelta(minutes=10)
                                    live = await db.get(LiveSession, session_id)
                                    assert live
                                    live.clock_origin_at = old
                                    first.started_at = first.ended_at = old
                                    review_id = str(first.id)
                                entry_room["stream_url"] = {
                                    "flv_pull_url": {
                                        "SD1": "http://pull-cold-f5.douyincdn.com/live/test.flv?fixture=1"
                                    }
                                }
                                await observe_again()
                                assert read.await_count == 1
                                with patch.dict(
                                    os.environ, {"AUTO_RECORD_REVIEW_DOUYIN_RUN": review_id}
                                ):
                                    await observe_again()
                                    await recorder(account, lease, session_id)
                            elif fault == "review":
                                # 用旧版的四次无媒体预检失败复现现场，保留原始历史和代次。
                                async with database.session_factory.begin() as db:
                                    original = (
                                        await db.scalars(
                                            select(RecordingRun).where(
                                                RecordingRun.session_id == session_id
                                            )
                                        )
                                    ).one()
                                    live = await db.get(LiveSession, session_id)
                                    assert live
                                    old = datetime.now(UTC) - timedelta(minutes=12)
                                    live.clock_origin_at = old - timedelta(seconds=5)
                                    original.started_at = original.ended_at = old
                                    for number in range(2, 5):
                                        blocked = uuid4()
                                        moment = old + timedelta(minutes=number)
                                        info = dict(original.process_info)
                                        info.pop("retry_policy", None)
                                        info["reconnect_attempt"] = number - 1
                                        db.add(
                                            RecordingRun(
                                                id=blocked,
                                                session_id=session_id,
                                                run_no=number,
                                                fence=number,
                                                state="FAILED",
                                                started_at=moment,
                                                ended_at=moment,
                                                process_info=info,
                                            )
                                        )
                                    prior_lease = (
                                        await db.scalars(
                                            select(RecordingLease).where(
                                                RecordingLease.session_id == session_id
                                            )
                                        )
                                    ).one()
                                    prior_lease.fence = 4
                                with patch.dict(
                                    os.environ, {"AUTO_RECORD_REVIEW_REDIRECT_RUN": str(uuid4())}
                                ):
                                    await observe_again()
                                    assert relay.await_count == 1
                                with patch.dict(
                                    os.environ, {"AUTO_RECORD_REVIEW_REDIRECT_RUN": str(blocked)}
                                ):
                                    await observe_again()
                                    await recorder(account, lease, session_id)
                            else:
                                await observe_again()
                        async with database.session() as db:
                            history = (
                                await db.scalars(
                                    select(RecordingRun)
                                    .where(RecordingRun.session_id == session_id)
                                    .order_by(RecordingRun.run_no)
                                )
                            ).all()
                            expected = {
                                "enter_limit": 6,
                                "enter_rejected": 1,
                                "enter_conflict": 1,
                                "orphan_enter": 3,
                                "limit": 6,
                                "orphan_network": 3,
                                "redirect": 1,
                                "denied": 1,
                            }.get(fault, 2)
                            assert read.await_count == expected
                            if fault.startswith("enter") or fault == "orphan_enter":
                                assert relay.await_count == {
                                    "enter": 1,
                                    "orphan_enter": 2,
                                    "enter_review": 1,
                                }.get(fault, 0)
                                for failed in history:
                                    if failed.state == "FAILED":
                                        assert "media_requested" not in failed.process_info
                                        assert failed.process_info["douyin_enter_failure"] == {
                                            "enter": "ENTER_NOT_LIVE",
                                            "enter_rejected": "ENTER_MISMATCH",
                                            "enter_conflict": "ENTER_ANCHOR_MISMATCH",
                                            "enter_review": "FLV_UNAVAILABLE",
                                        }.get(fault, "ENTER_NOT_SENT")
                                        assert "different" not in str(failed.process_info)
                            else:
                                relay_expected = (
                                    redirect_relays
                                    if rotated_redirect
                                    else expected * 2
                                    if douyin and fault == "limit"
                                    else expected + 1
                                    if douyin and fault == "orphan_network"
                                    else expected
                                )
                                assert relay.await_count == relay_expected
                            assert len(history) == (5 if fault == "review" else expected)
                            assert [r.process_info["reconnect_attempt"] for r in history] == (
                                [0, 1, 2, 3, 0] if fault == "review" else list(range(expected))
                            )
                            if fault == "review":
                                assert history[-1].process_info["reviewed_redirect_run"] == str(
                                    history[3].id
                                )
                                assert history[-1].fence > 4
                                assert "retry_since" not in history[-1].process_info
                                assert history[-1].process_info["start_ms"] >= 720_000
                            if fault == "douyin_redirect_review":
                                assert history[1].process_info["reviewed_redirect_run"] == str(
                                    history[0].id
                                )
                                assert history[1].process_info["reconnect_attempt"] == 1
                            if fault == "enter_review":
                                assert history[1].process_info["restart_failed_run"] == str(
                                    history[0].id
                                )
                                assert history[1].process_info["start_ms"] >= 600_000
                            if fault == "partial_header":
                                assert history[0].process_info["media_failure"] == "NETWORK"
                                assert (
                                    history[0].process_info["media_failure_detail"]
                                    == "HEADER_INTERRUPTED"
                                )
                            if fault == "not_found":
                                assert history[0].process_info["media_failure"] == "NETWORK"
                                assert (
                                    history[0].process_info["media_failure_detail"] == "NOT_FOUND"
                                )
                            if fault == "redirect":
                                assert (
                                    history[0].process_info["media_failure"] == "REDIRECT_REJECTED"
                                )
                                assert history[0].process_info["media_attempts"] == redirect_relays
                            elif fault == "denied":
                                assert history[0].state == "PERMISSION_REVIEW"
                            elif fault in (
                                "limit",
                                "enter_limit",
                                "enter_rejected",
                                "enter_conflict",
                            ):
                                assert all(r.state == "FAILED" for r in history)
                                if douyin and fault == "limit":
                                    assert all(
                                        r.process_info["media_attempts"] == 2 for r in history
                                    )
                            else:
                                assert history[-1].state == "STOPPED"
                                gap_row = await db.scalar(
                                    select(RecordingGap).where(
                                        RecordingGap.session_id == session_id
                                    )
                                )
                                if (douyin and fault == "enter") or (
                                    not douyin and fault in ("network", "not_found")
                                ):
                                    # 首轮没有产生媒体，自动重试的首段必须从零计，
                                    # 不能把开录前等待登记成录制暂停。
                                    assert gap_row is None
                                    assert history[-1].process_info["start_ms"] == 0
                                else:
                                    assert gap_row
                                    assert gap_row.start_ms == (20000 if process_failure else 0)
                            if process_failure:
                                assert history[0].process_info["recovered_video_end_ms"] == 20000
                                if douyin and fault == "orphan_network":
                                    # 新候选轮换让第一次接管直接成功，随后再自然
                                    # 形成一条连续的第三段，不再制造中间失败运行。
                                    assert [r.state for r in history] == [
                                        "INTERRUPTED",
                                        "STOPPED",
                                        "STOPPED",
                                    ]
                                    assert history[1].process_info["continued_from"] == str(
                                        history[0].id
                                    )
                                    assert history[1].process_info["media_attempts"] == 2
                                    assert history[-1].process_info["continued_from"] == str(
                                        history[1].id
                                    )
                                else:
                                    assert history[-1].process_info["continued_from"] == str(
                                        history[0].id
                                    )
                                assert (
                                    root / history[0].id.hex / "video-000001.mkv"
                                ).read_bytes() == b"unverified"
                        if process_failure:
                            index = await playback_index(database, session_id)
                            chained = douyin and fault == "orphan_network"
                            assert check_reconnections(
                                index,
                                list(history) if chained else [history[0], history[-1]],
                                require_automatic=True,
                                failed_runs=() if chained else tuple(history[1:-1]),
                            )
                        return
                    if process_failure and n == 1:
                        with patch.object(RecorderSupervisor, "_record", new=fail_after_prefix):
                            await recorder(account, lease, session_id)
                        await recorder(account, lease, session_id)
                        assert relay.await_count == 1
                        async with database.session_factory.begin() as db:
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            current.last_success_at = datetime.now(UTC)
                    await recorder(account, lease, session_id)
                    await recorder(account, lease, session_id)
                    await AutoRecorder(database, sessions, read, root, path, platform, failed_id)(
                        account, lease, session_id
                    )
                    assert relay.await_count == read.await_count == n + int(process_failure)
                    if not restart and not process_failure:
                        assert await watch(database, root, session_id, None) == 2
                        counts = await sample(database, root)
                        assert counts["enabled"] >= 1
                        assert counts["free_mib"] > 0
                    async with database.session_factory.begin() as db:
                        runs = (
                            await db.scalars(
                                select(RecordingRun)
                                .where(RecordingRun.session_id == session_id)
                                .order_by(RecordingRun.run_no)
                            )
                        ).all()
                        run = runs[-1]
                        if failed_id and n == 1:
                            assert len(runs) == 2
                            assert runs[0].id == failed_id
                            assert runs[0].state == "FAILED"
                            assert run.fence > runs[0].fence
                            assert run.process_info["restart_failed_run"] == str(failed_id)
                            gap = await db.scalar(
                                select(RecordingGap).where(RecordingGap.session_id == session_id)
                            )
                            assert gap
                            assert gap.start_ms == 0
                            assert gap.end_ms == run.process_info["start_ms"]
                            assert gap.precision == "WALL_CLOCK_ESTIMATE"
                            assert (
                                root / failed_id.hex / "video-000000.mkv"
                            ).read_bytes() == b"unsealed"
                        elif process_failure and n == 1:
                            assert len(runs) == 2
                            assert runs[0].state == "INTERRUPTED"
                            assert runs[0].process_info["recovered_video_end_ms"] == 20000
                            assert run.process_info["continued_from"] == str(runs[0].id)
                            assert run.process_info["reconnect_attempt"] == 1
                        else:
                            assert len(runs) == 1
                        assert run.state == "STOPPED", run.process_info.get("stop_reason")
                        assert await db.scalar(
                            select(MediaSegment.id).where(MediaSegment.run_id == run.id)
                        )
                        live = await db.get(LiveSession, session_id)
                        assert live
                        live.ended_at = datetime.now(UTC)
                        live.platform_state = "OFFLINE"
                        live.state = "CLOSED"
                        if not restart and not process_failure:
                            await notify_session(db, live, live.ended_at)
                    if not restart and not process_failure:
                        assert await next_session(database, live.created_at) == session_id
                        # 仅会话已封存时，本账号尚有 LIVE 监控，全局核验仍须让行。
                        assert (await inspect_session(database, root, session_id))[
                            "result"
                        ] == "BUSY"
                        async with database.session_factory.begin() as db:
                            current = await db.get(MonitorCursor, cursor.id)
                            assert current
                            assert current.account_id == account.id
                            assert current.state == "LIVE"
                            current.state = "OFFLINE"
                            current.last_success_at = datetime.now(UTC)
                            current.cursor_data = {
                                "last_known": "OFFLINE",
                                "revision": account.room_binding_revision,
                                "checked": current.last_success_at.isoformat(),
                            }
                        summary = await inspect_session(database, root, session_id)
                        assert summary["result"] == "ARCHIVE_DECODED", summary
                        assert summary["platform"] == platform
                        assert summary["videos"]
                        assert summary["indexed_coverage_pct"] == 100
                        assert await watch(database, root, None, live.created_at) == 0
                        if n == 2:
                            # 仅在测试的独立临时目录模拟媒体损坏。
                            clip = root / run.id.hex / "video-000000.mkv"
                            clip.write_bytes(b"bad")
                            assert await watch(database, root, session_id, None) == 1
    finally:
        await database.dispose()
