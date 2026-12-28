"""M1-13 / R4 D09-03、04。合成清单与样本时钟，不启动编解码器或外部服务。"""

import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import UUID, uuid4

import pytest

from finintel import live_maintenance
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import MediaSegment, RecordingRun
from finintel.recording import deferred_archive, dispatch
from finintel.recording.audio import decode_spools
from finintel.recording.lease import Ticket
from finintel.recording.rolling import RollingIndex, publish_manifest, sealed_digest
from finintel.recording.session import Session
from finintel.recording.speech import split_points
from finintel.recording.supervisor import RecorderSupervisor
from finintel.transcription import AudioSegment


def _spool(folder: Path, seq: int, start_ms: int, end_ms: int) -> None:
    name = f"spool-{seq:06d}.ts"
    (folder / name).write_bytes(b"G" + bytes([seq]) * 187)
    with (folder / "spool.csv").open("a", encoding="utf-8") as rows:
        rows.write(f"{name},{Decimal(start_ms) / 1000},{Decimal(end_ms) / 1000}\n")


@pytest.mark.parametrize(
    ("piece_ms", "gap_ms", "first_ms", "after_one_ms"),
    [(6000, 0, 30000, 24000), (8000, 0, 40000, 32000), (6000, 1444, 31444, 25444)],
)
def test_first_audio_window_needs_five_closed_pieces_and_a_successor(
    tmp_path: Path, piece_ms: int, gap_ms: int, first_ms: int, after_one_ms: int
) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, trial=True)
    index = RollingIndex(tmp_path, ticket, 0)
    cursor = 0
    for seq in range(5):
        if seq == 2:
            cursor += gap_ms
        _spool(tmp_path, seq, cursor, cursor + piece_ms)
        cursor += piece_ms
        # CSV 已有当前行，缺少后继文件时仍不能提交这片。
        preview = index.checkpoint(publish_live=True)
        assert not preview or "audio_batches" not in preview
        assert len(index.pending) == seq
        assert not index.pieces
    (tmp_path / "spool-000005.ts").touch()
    checkpoint = index.checkpoint(publish_live=True)
    assert checkpoint
    assert checkpoint["audio_batches"] == 1
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=1,
        state="RECORDING",
        process_info=checkpoint,
    )
    records = dispatch._manifest(tmp_path, run, real=True)
    assert records[-1][1] == first_ms
    assert records[-1][1] - records[0][1] == after_one_ms
    assert checkpoint["recorded_media_ms"] == 5 * piece_ms
    assert dispatch._batches(records) == ([(0, 2), (2, 5)] if gap_ms else [(0, 5)])


@pytest.mark.parametrize("pieces", range(1, 11))
def test_final_manifest_releases_short_session_or_remaining_tail(
    tmp_path: Path, pieces: int
) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1)
    store = Mock(acquire=AsyncMock(return_value=ticket), update=AsyncMock())
    supervisor = RecorderSupervisor(tmp_path, store)
    folder = tmp_path / ticket.run_id.hex
    # 最后一片比常规 6 秒短，尾部再多一个采样，毫秒终点向上取整。
    end_ms = (pieces - 1) * 6000 + 1251

    async def record(
        fds: tuple[int, ...],
        path: Path,
        active: Ticket,
        source: bytes,
        index: RollingIndex,
        guard: object,
    ) -> None:
        for seq in range(pieces):
            _spool(path, seq, seq * 6000, min((seq + 1) * 6000, end_ms))
            index.checkpoint(publish_live=True)
        assert len(index.pieces) == (5 if pieces > 5 else 0)
        (path / "video-000000.mkv").write_bytes(b"fixture")
        (path / "video.csv").write_text(
            f"video-000000.mkv,0,{Decimal(end_ms) / 1000}\n", encoding="utf-8"
        )

    with (
        patch.object(supervisor, "_record", side_effect=record),
        patch("finintel.recording.supervisor.reserve_capacity", return_value=nullcontext(Mock())),
    ):
        result = asyncio.run(
            supervisor.capture(
                Session(ticket.session_id, datetime(2026, 1, 1, tzinfo=UTC)),
                ticket.creator_id,
                b"G" + bytes(187),
                start_ms=0,
            )
        )
    assert result.session.last_end_ms == end_ms
    final = store.update.await_args
    assert final.kwargs["terminal"] == "RECONNECT_WAIT"
    info = final.args[1]
    assert info["audio_batches"] == (1 if pieces <= 5 else 2)
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=1,
        state=final.kwargs["terminal"],
        process_info=info,
    )
    records = dispatch._manifest(folder, run)
    groups = dispatch._batches(records)
    assert groups == ([(0, pieces)] if pieces <= 5 else [(0, 5), (5, pieces)])
    start, end = groups[-1]
    parts = dispatch._read(folder, start, records[start:end])
    samples = (len(parts) - 1) * 6 * 16000 + 20001
    pcm = b"\x01\x00" * samples
    decoder = Mock(returncode=0, communicate=AsyncMock(return_value=(pcm, b"")))
    with patch("asyncio.create_subprocess_exec", return_value=decoder) as launch:
        if len(parts) < 5:
            with pytest.raises(ValueError, match="无效音频分片批次"):
                asyncio.run(decode_spools(run.id, 0, records[start][0], parts))
            launch.assert_not_awaited()
        tail = asyncio.run(
            decode_spools(run.id, len(groups) - 1, records[start][0], parts, tail=len(parts) < 5)
        )
    launch.assert_awaited_once()
    decoder.communicate.assert_awaited_once_with(b"".join(parts))
    audio = AudioSegment.from_wav(
        tail.wav,
        run_id=tail.run_id,
        seq=tail.seq,
        start_ms=tail.start_ms,
        sample_count=tail.sample_count,
    )
    assert (audio.start_ms, audio.end_ms, audio.sample_count) == (start * 6000, end_ms, samples)
    assert tail.wav[44:] == pcm


def _jump_clock() -> dispatch.PacketClock:
    """60 个合成 AAC 包在第 30 包后断开 1,444 ms，两边均只有 640 ms。"""
    data = {
        "streams": [{"codec_name": "aac", "time_base": "1/90000", "sample_rate": "48000"}],
        "packets": [
            {"pts": i * 1920 + (1444 * 90 if i >= 30 else 0), "duration": 1920, "data_hash": str(i)}
            for i in range(60)
        ],
    }
    with patch("subprocess.run", return_value=Mock(stdout=json.dumps(data).encode(), stderr=b"")):
        return dispatch._packet_clock((b"fixture",))


@pytest.mark.parametrize(
    ("case", "spans", "expected"),
    [
        ("short", [(0, 5999)], [(0, 5999)]),
        ("pause", [(0, 6000)], [(0, 3000), (3000, 6000)]),
        ("continuous", [(0, 6000)], [(0, 6000)]),
        ("spool_gap", [(0, 640), (2084, 2724)], [(0, 640), (2084, 2724)]),
        ("packet_gap", [(0, 2724)], [(0, 640), (2084, 2724)]),
    ],
)
def test_short_tail_dispatch_keeps_samples_and_never_joins_across_missing_audio(
    tmp_path: Path, case: str, spans: list[tuple[int, int]], expected: list[tuple[int, int]]
) -> None:
    # 仅借用供应商类型分派到停顿切分逻辑。数据库、解码器、持久化和建任务均为替身。
    sid, rid = uuid4(), uuid4()
    folder = tmp_path / rid.hex
    folder.mkdir()
    segments = []
    digests = []
    for seq, (start, end) in enumerate(spans):
        _spool(folder, seq, start, end)
        name = f"spool-{seq:06d}.ts"
        segments.append([name, start, end, 188])
        digests.append(sealed_digest(folder / name))
    digest = publish_manifest(
        folder / "manifest.json",
        {
            "session": str(sid),
            "run": str(rid),
            "fence": 1,
            "segments": segments,
            "spool_sha256": digests,
        },
    )
    run = RecordingRun(
        id=rid,
        session_id=sid,
        run_no=1,
        fence=1,
        state="STOPPED",
        ended_at=datetime(2026, 1, 1, tzinfo=UTC),
        process_info={"manifest": "manifest.json", "manifest_sha256": digest, "audio_batches": 1},
    )
    runtime, providers = MagicMock(), MagicMock()
    providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
    db = runtime.database.session.return_value.__aenter__.return_value
    db.scalar = AsyncMock(return_value=run)
    db.execute = AsyncMock(return_value=Mock(all=Mock(return_value=[])))
    db.scalars = AsyncMock(return_value=[])
    clocks = [
        dispatch.PacketClock(Fraction(a, 1000), Fraction(b - a, 1000), Fraction(b, 1000))
        for a, b in spans
    ]
    if case == "packet_gap":
        clocks = [_jump_clock()]
    # 每毫秒取不同的合成样本，防止重复前半段也能通过字节数核对。
    pcm = [
        b"".join(
            (int(c.first * 1000) + ms).to_bytes(2, "little") * 16
            for ms in range(int(c.pcm_span * 1000))
        )
        for c in clocks
    ]
    decoders = [Mock(returncode=0, communicate=AsyncMock(return_value=(raw, b""))) for raw in pcm]
    # 静音末端减去 120 ms，得到 3,000 ms 候选；右侧若只剩 2,999 ms 就不切。
    pauses = [(2600 * 16, 3120 * 16)] if case in ("short", "pause") else []

    async def scan() -> int:
        tasks = await dispatch.dispatch_audio(
            runtime, providers, tmp_path, rid, missing_only=True, real_sessions=(sid,)
        )
        return len(tasks)

    with (
        patch.object(dispatch, "_packet_clock", side_effect=clocks) as inspect,
        patch.object(dispatch, "pauses", return_value=pauses) as detect,
        patch("asyncio.create_subprocess_exec", side_effect=decoders) as launch,
        patch.object(dispatch, "seal_audio", side_effect=[uuid4() for _ in expected]) as seal,
        patch.object(dispatch, "enqueue_asr") as enqueue,
        patch.object(dispatch, "lock_retained_run", return_value=run),
    ):
        assert asyncio.run(scan()) == len(expected)
        assert dispatch.audio_dispatch_confirmed(run.process_info)
        chunks = [call.args[2] for call in seal.await_args_list]
        assert [(c.start_ms, c.end_ms) for c in chunks] == expected
        assert b"".join(c.wav[44:] for c in chunks) == b"".join(pcm)
        assert [
            (call.kwargs["audio"].start_ms, call.kwargs["audio"].end_ms)
            for call in enqueue.await_args_list
        ] == expected
        assert [call.kwargs["sequence_no"] for call in enqueue.await_args_list] == list(
            range(len(expected))
        )

        # 重扫已完整登记的尾批，只有清单确认，不再解码、切分或建任务。
        db.scalars.return_value = [
            MediaSegment(
                run_id=rid,
                sequence_no=c.seq,
                start_ms=c.start_ms,
                end_ms=c.end_ms,
                source_pts={
                    "speech": call.kwargs["speech_plan"],
                    "sample_count": c.sample_count,
                    **(
                        {"audio_packet_end": str(call.kwargs["packet_end"])}
                        if call.kwargs["packet_end"] is not None
                        else {}
                    ),
                },
            )
            for c, call in zip(chunks, seal.await_args_list, strict=True)
        ]
        assert asyncio.run(scan()) == 0
        assert inspect.call_count == launch.await_count == len(clocks)
        assert detect.call_count == (0 if case == "packet_gap" else len(clocks))
        assert seal.await_count == enqueue.await_count == len(expected)
    providers.registration.return_value.provider.transcribe.assert_not_called()


def test_dense_pauses_cap_a_continuous_batch_at_seven_asr_inputs() -> None:
    # 30 秒内有 9 个合成停顿，切点相隔恰好 3 秒。只比较 ASR 输入数量。
    candidates = [((t - 400) * 16, (t + 120) * 16) for t in range(3000, 30000, 3000)]
    assert split_points(30000 * 16, candidates) == [
        t * 16 for t in (0, 3000, 6000, 9000, 12000, 15000, 18000, 30000)
    ]


@pytest.mark.parametrize(("stage", "sleep_seconds"), [("archive", 5), ("audio", 1)])
@pytest.mark.parametrize("work_seconds", [0, 7])
def test_tail_scans_sleep_after_work(
    tmp_path: Path, stage: str, sleep_seconds: int, work_seconds: int
) -> None:
    """推进模拟秒数，不真实等待。周期休眠只限制空闲等待，不限制上一轮工作量。"""
    starts: list[float] = []
    sleeps: list[float] = []
    now = 0.0

    async def page(*args: object, **kwargs: object) -> None:
        nonlocal now
        starts.append(now)
        now += work_seconds

    async def sleep(delay: float) -> None:
        nonlocal now
        sleeps.append(delay)
        now += delay
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    scan = (
        deferred_archive.watch_deferred(MagicMock(), tmp_path)
        if stage == "archive"
        else live_maintenance._poll("audio", page, interval=live_maintenance.SCAN_SECONDS["audio"])
    )
    with (
        patch("asyncio.sleep", side_effect=sleep),
        patch.object(deferred_archive, "reconcile_deferred", side_effect=page),
        patch("finintel.recording.timeout_tail.scan_timeout", return_value=None),
        patch("finintel.recording.flv_retry.retry_closed_flv", return_value=None),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(scan)
    assert sleeps == [sleep_seconds] * 2
    assert starts == [0, work_seconds + sleep_seconds]


def test_failed_final_manifest_caps_each_retry_delay_but_keeps_retrying(tmp_path: Path) -> None:
    """仅检查尾批依赖的异步封存退避，替换数据库、封存操作及单调时钟。"""
    rid = uuid4()
    database = MagicMock()
    db = database.session.return_value.__aenter__.return_value
    db.scalars = AsyncMock(return_value=[rid])
    retries: dict[UUID, tuple[int, float]] = {}
    delays = [15, 30, 60, 120, 240, 300, 300]
    with (
        patch.object(deferred_archive, "time") as clock,
        patch.object(
            deferred_archive, "finalize_deferred", side_effect=[ValueError] * len(delays) + [None]
        ) as seal,
    ):
        now = 0.0
        for attempt, delay in enumerate(delays, 1):
            clock.monotonic.return_value = now
            asyncio.run(deferred_archive.reconcile_deferred(database, tmp_path, retries=retries))
            now += delay
            assert retries[rid] == (attempt, now)
            clock.monotonic.return_value = now - 0.001
            asyncio.run(deferred_archive.reconcile_deferred(database, tmp_path, retries=retries))
            assert seal.await_count == attempt
        clock.monotonic.return_value = now
        asyncio.run(deferred_archive.reconcile_deferred(database, tmp_path, retries=retries))
    assert seal.await_count == len(delays) + 1
    assert not retries
