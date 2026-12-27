"""M1-14：从已提交的音频恢复。只模拟存储、解码和 Task 事务，不启动 Worker。"""

import asyncio
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import MediaSegment, RecordingRun
from finintel.live_maintenance import account_scanner
from finintel.pipeline_observation import ScanPage
from finintel.recording.audio import AudioSegment
from finintel.recording.audio_status import audio_dispatch_confirmed
from finintel.recording.dispatch import PacketClock
from finintel.recording.recovery import recover_page
from finintel.recording.speech import VERSION


def _rows(*items: object) -> MagicMock:
    result = MagicMock()
    result.all.return_value = list(items)
    return result


def _sql(query: Select[object]) -> str:
    dialect: type[Dialect] = postgresql.dialect
    return str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.parametrize("cut", ["before_task", "rollback", "lost_ack"])
def test_resume_frozen_piece_after_sealing(tmp_path: Path, cut: str) -> None:
    """同一批切两片，首片已有任务。第二批不可核验，不得拿它补齐计数。"""
    sid, content, digest = uuid4(), uuid4(), "a" * 64
    run = RecordingRun(
        id=uuid4(),
        session_id=sid,
        run_no=1,
        state="STOPPED",
        ended_at=datetime.now(UTC),
        process_info={
            "continuous": True,
            "synthetic": False,
            "manifest_sha256": digest,
            "audio_batches": 2,
            "audio_unverified_batches": [1],
        },
    )
    plan = {"version": VERSION, "points": [0, 16000, 32000], "batch": 0, "onsets": []}
    pieces = [
        MediaSegment(
            run_id=run.id,
            artifact_id=uuid4(),
            track="audio",
            sequence_no=i,
            start_ms=i * 1000,
            end_ms=(i + 1) * 1000,
            source_pts={
                "speech": {**plan, "index": i},
                "sample_count": 16000,
                **({"audio_packet_end": "2"} if i else {}),
            },
        )
        for i in range(2)
    ]
    runtime, providers = MagicMock(), MagicMock()
    runtime.config = None
    runtime.create_task = AsyncMock()
    providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
    db = runtime.database.session.return_value.__aenter__.return_value
    db.get = AsyncMock(return_value=run)
    db.scalar = AsyncMock(return_value=run)
    completed: dict[UUID, str] = {}

    async def scan(registered: list[MediaSegment]) -> None:
        # 分页结果、同场前序 run、冻结计划、带 ASR 任务的片。冷启动须重查终场。
        db.execute = AsyncMock(
            side_effect=[
                _rows((run.id, digest, audio_dispatch_confirmed(run.process_info))),
                _rows(),
            ]
        )
        db.scalars = AsyncMock(side_effect=[pieces, registered])
        await recover_page(
            runtime, providers, tmp_path, real_sessions=(sid,), completed_manifests=completed
        )
        # 已提交、暂停、费用待核、已结算释放保护的任务都归运行时，不能按状态重建。
        query = _sql(db.scalars.await_args.args[0])
        assert "media_holds.artifact_id = finintel.media_segments.artifact_id" in query
        assert "tasks.id = finintel.media_holds.task_id" in query
        assert "media_holds.reason = 'asr'" in query
        assert "tasks.kind = 'live_segment.asr'" in query
        assert f"media_segments.run_id = '{run.id}'" in query
        assert "media_segments.track = 'audio'" in query
        assert all(key not in query for key in ("released_at", "tasks.state", "tasks.control"))

    records = [(i * 400, (i + 1) * 400, 188, digest) for i in range(10)]
    decoded = AudioSegment(run.id, 0, 0, 32000, bytes(44 + 64000))
    evidence = ScanPage("asr", sid)
    with (
        patch("finintel.recording.dispatch._manifest", return_value=records),
        patch("finintel.recording.dispatch._read", return_value=(b"fixture",)) as read,
        patch(
            "finintel.recording.dispatch._packet_clock",
            return_value=PacketClock(Fraction(0), Fraction(2), Fraction(2)),
        ),
        patch("finintel.recording.dispatch.decode_spools", return_value=decoded),
        patch("finintel.recording.dispatch.pauses") as redetect,
        patch("finintel.recording.dispatch.seal_audio", return_value=pieces[1].artifact_id) as seal,
        patch("finintel.recording.dispatch.lock_retained_run", return_value=run),
        patch("finintel.transcription.persistence._provider", return_value=(None, "fake", None)),
        patch("finintel.transcription.persistence._media", return_value=(content, sid)) as media,
    ):
        with evidence.tracking():
            if cut == "rollback":
                runtime.create_task.side_effect = RuntimeError("建单事务回滚")
                asyncio.run(scan(pieces[:1]))
                assert list(evidence.missing) == [
                    runtime.create_task.await_args.args[0].idempotency_key()
                ]
            else:
                # 在媒体登记返回后、建单前取消，或 Task 已提交但 Worker 未收到返回。
                target = media if cut == "before_task" else runtime.create_task
                target.side_effect = asyncio.CancelledError
                with pytest.raises(asyncio.CancelledError):
                    asyncio.run(scan(pieces[:1]))
                assert not evidence.missing
                target.side_effect = None
        assert not completed
        assert not audio_dispatch_confirmed(run.process_info)
        assert runtime.create_task.await_count == int(cut != "before_task")
        runtime.create_task.side_effect = None
        asyncio.run(scan(pieces if cut == "lost_ack" else pieces[:1]))
        assert completed == {run.id: digest}
        assert audio_dispatch_confirmed(run.process_info)
        completed.clear()
        asyncio.run(scan(pieces))
        assert completed == {run.id: digest}
        redetect.assert_not_called()
        assert seal.await_count == read.call_count == (1 if cut == "lost_ack" else 2)
        for call in seal.await_args_list:
            assert call.args[2].seq == 1
            assert call.kwargs["speech_plan"] == pieces[1].source_pts["speech"]
        drafts = [call.args[0] for call in runtime.create_task.await_args_list]
        assert len(drafts) == (2 if cut == "rollback" else 1)
        assert len({draft.idempotency_key() for draft in drafts}) == 1
        assert drafts[0].hold_artifact_id == pieces[1].artifact_id
        assert drafts[0].semantic_inputs["sequence_no"] == 1
        assert drafts[0].semantic_inputs["audio"]["start_ms"] == 1000


def test_old_run_pages_continue_while_live_manifest_advances(tmp_path: Path) -> None:
    """每场独立翻页。旧场首个 run 失败，另场新清单与旧场后页仍可推进。"""
    old, live, active = uuid4(), uuid4(), uuid4()
    first, second, third = (UUID(int=i) for i in (1, 2, 3))
    before, after = "a" * 64, "b" * 64
    runtime, providers = MagicMock(), MagicMock()
    db = runtime.database.session.return_value.__aenter__.return_value
    db.execute = AsyncMock(
        side_effect=[
            _rows((active, before, True)),
            _rows((first, "1", False), (second, "2", False)),
            _rows((active, after, True)),
            _rows((third, "3", False)),
            _rows((active, after, True)),
            _rows((first, "1", False), (second, "2", True)),
        ]
    )
    current = RecordingRun(id=active, ended_at=None, process_info={"manifest_sha256": before})

    def closed(run_id: UUID) -> RecordingRun:
        digest = str(run_id.int)
        return RecordingRun(
            id=run_id,
            ended_at=datetime.now(UTC),
            process_info={
                "manifest_sha256": digest,
                "audio_dispatch_complete": True,
                "audio_dispatch_sha256": digest,
            },
        )

    db.get = AsyncMock(side_effect=[current, closed(second), current, closed(third), closed(first)])
    cache: dict[UUID, str] = {}

    async def scan(session: UUID, cursor: UUID | None) -> UUID | None:
        return await recover_page(
            runtime,
            providers,
            tmp_path,
            after=cursor,
            limit=2,
            real_sessions=(session,),
            completed_manifests=cache,
        )

    async def exercise() -> None:
        poll = account_scanner(runtime, "asr", scan)
        await poll(None)
        assert cache == {active: before, second: "2"}
        assert current.process_info["manifest_sha256"] == after
        await poll(None)
        assert cache == {active: after, second: "2", third: "3"}
        await poll(None)
        assert cache == {active: after, first: "1", second: "2", third: "3"}

    async def send(
        _runtime: object, _providers: object, _root: Path, run_id: UUID, **kwargs: object
    ) -> list[object]:
        if run_id == first and second not in cache:
            raise OSError
        if run_id == second:
            # 旧场尚在派发，另场已发布新片。下一轮须看新摘要，且旧场仍从后页继续。
            current.process_info = {"manifest_sha256": after}
        return []

    with (
        patch("finintel.live_maintenance.eligible_page", return_value=([live, old], None)),
        patch("finintel.recording.recovery.dispatch_audio", side_effect=send) as dispatch,
    ):
        asyncio.run(exercise())
    assert [call.args[3] for call in dispatch.await_args_list] == [
        active,
        first,
        second,
        active,
        third,
        first,
    ]
    for call in dispatch.await_args_list:
        session = live if call.args[3] == active else old
        assert call.kwargs == {"missing_only": True, "real_sessions": (session,)}
    pages = [_sql(call.args[0]) for call in db.execute.await_args_list]
    assert all(
        "ORDER BY finintel.recording_runs.id" in query and "LIMIT 2" in query for query in pages
    )
    assert f"recording_runs.id > '{second}'" in pages[3]
    assert all("recording_runs.id >" not in pages[i] for i in (0, 1, 2, 4, 5))


def test_ineligible_after_selection_does_not_read_or_acknowledge(tmp_path: Path) -> None:
    """选中后租约失效或被列入删除计划，派发前必须重新应用同一准入条件。"""
    sid, run_id = uuid4(), uuid4()
    runtime, providers = MagicMock(), MagicMock()
    providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
    db = runtime.database.session.return_value.__aenter__.return_value
    db.execute = AsyncMock(return_value=_rows((run_id, "c" * 64, False)))
    db.scalar = AsyncMock(return_value=None)
    completed: dict[UUID, str] = {}
    with (
        patch("finintel.recording.dispatch._manifest") as read,
        patch("finintel.recording.dispatch.enqueue_asr") as enqueue,
    ):
        asyncio.run(
            recover_page(
                runtime, providers, tmp_path, real_sessions=(sid,), completed_manifests=completed
            )
        )
    assert not completed
    read.assert_not_called()
    enqueue.assert_not_awaited()
    for statement in (db.execute.await_args.args[0], db.scalar.await_args.args[0]):
        query = _sql(statement)
        assert f"recording_runs.session_id IN ('{sid}')" in query
        assert "recording_leases.fence = finintel.recording_runs.fence" in query
        assert "recording_leases.expires_at > clock_timestamp()" in query
        assert "history.deleted.live." in query
        assert "->> 'synthetic') AS BOOLEAN) IS NOT true" in query
        assert "->> 'continuous') AS BOOLEAN) IS true" in query
        assert "recording_runs.state IN ('INTERRUPTED', 'STOPPED')" in query


@pytest.mark.parametrize("ended", [False, True])
def test_tail_published_during_dispatch_needs_its_own_pass(tmp_path: Path, ended: bool) -> None:
    """在同一 run 旧前缀派发挂起期间发布下一批或终场尾片，旧返回不能确认新清单。"""
    sid, run_id = uuid4(), uuid4()
    before, after = "a" * 64, "b" * 64
    runtime, providers = MagicMock(), MagicMock()
    db = runtime.database.session.return_value.__aenter__.return_value
    db.execute = AsyncMock(
        side_effect=[
            _rows((run_id, before, True)),
            _rows((run_id, after, not ended)),
            _rows((run_id, after, True)),
        ]
    )
    current = RecordingRun(id=run_id, ended_at=None, process_info={"manifest_sha256": before})
    db.get = AsyncMock(return_value=current)
    cache: dict[UUID, str] = {}

    async def scan() -> None:
        await recover_page(
            runtime, providers, tmp_path, real_sessions=(sid,), completed_manifests=cache
        )

    async def exercise() -> None:
        started, resume = asyncio.Event(), asyncio.Event()
        observed: list[str] = []

        async def send(*args: object, **kwargs: object) -> list[object]:
            observed.append(current.process_info["manifest_sha256"])
            if len(observed) == 1:
                started.set()
                await resume.wait()
            elif ended:
                current.process_info.update(
                    audio_dispatch_complete=True, audio_dispatch_sha256=after
                )
            return []

        with patch("finintel.recording.recovery.dispatch_audio", side_effect=send):
            async with asyncio.timeout(2), asyncio.TaskGroup() as group:
                group.create_task(scan())
                await started.wait()
                current.process_info = {"manifest_sha256": after}
                if ended:
                    current.ended_at = datetime.now(UTC)
                resume.set()
            assert cache.get(run_id) != after
            await scan()
            assert cache == {run_id: after}
            await scan()
            assert observed == [before, after]

    asyncio.run(exercise())
