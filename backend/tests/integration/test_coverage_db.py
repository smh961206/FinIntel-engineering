"""临时 PG17 下的合成结算输入。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select

from finintel.ai.models import ASRResponse, ProviderUsage
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.timeline.coverage import read_coverage
from finintel.timeline.progress import read_progress
from finintel.transcription.persistence import _merge_empty_recovery

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


async def seed_ended(
    database: Database,
    segments: tuple[tuple[int, int, str], ...] = ((0, 1000, "样本原文"), (1000, 3000, "")),
    *,
    verified_silence: bool = False,
    failed_recovery: bool = False,
    marked_source: bool = False,
    append_to: UUID | None = None,
) -> UUID:
    if append_to is None:
        _, content, session = await create_live(database)
    else:
        session = append_to
    end = datetime.now(UTC) - timedelta(minutes=10)
    start = end - timedelta(milliseconds=segments[-1][1])
    async with database.session_factory.begin() as db:
        live = await db.get(LiveSession, session)
        assert live
        sequence = 0
        if append_to is not None:
            content = live.content_id
            existing = await db.scalar(
                select(RecordingRun).where(RecordingRun.session_id == session)
            )
            assert existing
            run = existing
            sequence = len(
                (
                    await db.scalars(
                        select(MediaSegment.id).where(
                            MediaSegment.run_id == run.id, MediaSegment.track == "audio"
                        )
                    )
                ).all()
            )
        else:
            live.detected_at = live.clock_origin_at = start
            live.ended_at = end
            live.state = "FINALIZING"
            live.platform_state = "OFFLINE"
            run = RecordingRun(
                session_id=session,
                run_no=1,
                fence=1,
                state="STOPPED",
                started_at=start,
                ended_at=end + timedelta(seconds=1),
                process_info={"synthetic": True, "last_end_ms": segments[-1][1]},
            )
            db.add(run)
            await db.flush()
        for seq, (left, right, text) in enumerate(segments, sequence):
            digest = uuid4().hex + uuid4().hex
            blob = MediaBlob(
                sha256=digest,
                size_bytes=44 + (right - left) * 32,
                relative_path=f"{digest}.wav",
                mime_type="audio/wav",
                state="ready",
                sealed_at=end,
            )
            db.add(blob)
            await db.flush()
            artifact = MediaArtifact(
                content_id=content,
                blob_id=blob.id,
                kind="audio",
                part_no=1,
                duration_ms=right - left,
                retention_class="seven_days",
            )
            db.add(artifact)
            await db.flush()
            segment = MediaSegment(
                run_id=run.id,
                artifact_id=artifact.id,
                track="audio",
                sequence_no=seq,
                start_ms=left,
                end_ms=right,
                precision="SEGMENT",
                source_pts={"sample_count": (right - left) * 16, "sample_rate": 16000},
            )
            db.add(segment)
            await db.flush()
            if not text and not (verified_silence or failed_recovery):
                continue
            asr_run = None
            if not text:
                asr_run = AgentRun(
                    agent_kind="live_asr",
                    model_snapshot={"provider": "deepseek", "model_id": "synthetic"},
                    input_manifest={"synthetic": True},
                    state="VALIDATED",
                )
                db.add(asr_run)
                await db.flush()
            raw = Document(kind="raw_asr", content_id=content)
            db.add(raw)
            await db.flush()
            body = text
            payload: dict[str, object] = {"simulated": False} if marked_source else {}
            if asr_run:
                payload = {
                    "text": "",
                    "duration_seconds": str((right - left) / 1000),
                    "provider_request_id": f"synthetic-{seq}",
                    "usage": {"audio_seconds": str((right - left) / 1000), "requests": 1},
                    "actual_cost": "0.001",
                    "cost_currency": "CNY",
                    "simulated": False,
                    "audio_quality": None,
                }
            if failed_recovery and not text:
                duration = Decimal(right - left) / 1000

                def response(request_id: str, cost: str, length: Decimal = duration) -> ASRResponse:
                    return ASRResponse(
                        text="",
                        duration_seconds=length,
                        provider_request_id=request_id,
                        usage=ProviderUsage(audio_seconds=length, requests=1),
                        actual_cost=Decimal(cost),
                        cost_currency="CNY",
                        audio_quality={"rms_dbfs": -41.9, "gain_db": 0},
                    )

                merged = _merge_empty_recovery(
                    response("initial", "0.01"), response("gain", "0.02")
                )
                payload = merged.model_dump(mode="json")
                body = merged.text
            version = DocumentVersion(
                document_id=raw.id,
                revision=1,
                origin="source",
                body=body,
                payload=payload,
                schema_version="raw_asr.v1",
                input_hash=digest,
                agent_run_id=asr_run.id if asr_run else None,
            )
            db.add(version)
            await db.flush()
            raw.current_version_id = version.id
            db.add(
                SourceAnchor(
                    source_version_id=version.id,
                    artifact_id=artifact.id,
                    media_segment_id=segment.id,
                    part_no=1,
                    start_ms=left,
                    end_ms=right,
                    precision="SEGMENT",
                    quote_text=body,
                )
            )
            db.add(
                TranscriptSegment(
                    content_id=content,
                    artifact_id=artifact.id,
                    raw_document_id=raw.id,
                    part_no=1,
                    sequence_no=seq,
                    start_ms=left,
                    end_ms=right,
                    precision="SEGMENT",
                )
            )
    return session


def test_ended() -> None:
    asyncio.run(_verify())


async def _verify() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database)
        async with database.session_factory.begin() as db:
            first = await read_coverage(db, session, lock=True)
            assert first.sealed_at - first.ended_at == timedelta(seconds=1)
            assert (first.audio_ms, first.transcribed_ms, first.corrected_ms) == (3000, 1000, 0)
            line = first.lines[0]
            row = await db.scalar(
                select(TranscriptSegment).where(TranscriptSegment.content_id == first.content_id)
            )
            assert row
            correction = Document(content_id=first.content_id, kind="transcript")
            db.add(correction)
            await db.flush()
            version = DocumentVersion(
                document_id=correction.id,
                revision=1,
                origin="human",
                body="样本原文。",
                schema_version="1",
                input_hash="f" * 64,
            )
            db.add(version)
            await db.flush()
            row.corrected_document_id = correction.id
            correction.current_version_id = version.id
            db.add(VersionCitation(version_id=version.id, anchor_id=line.anchor_id, position=0))
            db.add(
                VersionInput(
                    version_id=version.id, input_version_id=line.raw_version_id, role="raw_asr"
                )
            )
            await db.flush()
            second = await read_coverage(db, session, lock=True)
            assert second.corrected_ms == 1000
            assert second.lines[0].text == "样本原文。"
            assert second.lines[0].raw_text == "样本原文"
            assert second.gaps[0].reason == "ASR_MISSING"
            # 人工稿撤回后不应静默退回原文，也不能继续把已归档版本算作已校对。
            correction.state = "archived"
            await db.flush()
            with pytest.raises(ValueError, match="校对稿已失效"):
                await read_coverage(db, session, lock=True)
            correction.state = "active"
            await db.flush()
            assert await read_coverage(db, session, lock=True) == second
            live = await db.get(LiveSession, session)
            assert live
            live.platform_state = "UNKNOWN"
            await db.flush()
            with pytest.raises(ValueError, match="下播"):
                await read_coverage(db, session)
    finally:
        await database.dispose()


def test_verified_silence_is_separate_from_missing_asr() -> None:
    asyncio.run(_verify_silence())


async def _verify_silence() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database, verified_silence=True)
        async with database.session_factory.begin() as db:
            coverage = await read_coverage(db, session, lock=True)
            assert coverage.audio_ms == 3000
            assert coverage.transcribed_ms == 1000
            assert coverage.no_speech_ms == 2000
            assert [gap.reason for gap in coverage.gaps] == ["CORRECTION_MISSING"]
            progress = await read_progress(db, session, coverage.content_id)
            # 已验证的静音不伪装成“直播转写覆盖”。只有真正形成正文的
            # 1000 毫秒计入逐字稿覆盖，UI 与冻结覆盖率保持同一口径。
            assert progress.audio_bps == 10000
            assert progress.transcript_bps == 3333
            assert progress.transcript_gap_count == 0
            assert [(g.start_ms, g.end_ms) for g in progress.empty_asr_ranges] == [(1000, 3000)]
            run_id = await db.scalar(
                select(DocumentVersion.agent_run_id)
                .join(Document, Document.current_version_id == DocumentVersion.id)
                .join(TranscriptSegment, TranscriptSegment.raw_document_id == Document.id)
                .where(TranscriptSegment.content_id == coverage.content_id)
                .where(DocumentVersion.body == "")
            )
            run = await db.get(AgentRun, run_id)
            assert run
            run.state = "UNKNOWN_EXTERNAL"
            await db.flush()
            unverified = await read_coverage(db, session, lock=True)
            assert unverified.no_speech_ms == 0
            progress = await read_progress(db, session, coverage.content_id)
            assert not progress.empty_asr_ranges
            assert progress.transcript_gap_count == 1
            assert [(g.start_ms, g.end_ms) for g in progress.transcript_gaps] == [(1000, 3000)]
            assert [(gap.start_ms, gap.end_ms, gap.reason) for gap in unverified.gaps] == [
                (0, 1000, "CORRECTION_MISSING"),
                (1000, 3000, "ASR_MISSING"),
            ]
    finally:
        await database.dispose()


def test_settled_empty_gain_recovery_is_verified_no_speech() -> None:
    asyncio.run(_verify_empty_gain_recovery())


async def _verify_empty_gain_recovery() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(
            database,
            ((0, 25544, "开头"), (25544, 29995, ""), (29995, 62998, ""), (62998, 71703, "后续")),
            failed_recovery=True,
        )
        async with database.session() as db:
            coverage = await read_coverage(db, session)
            assert coverage.no_speech_ms == 37454
            progress = await read_progress(db, session, coverage.content_id)
            assert progress.transcript_bps == coverage.transcribed_bps
            assert not progress.transcript_gaps
            assert [(g.start_ms, g.end_ms) for g in progress.empty_asr_ranges] == [(25544, 62998)]
            assert progress.empty_asr_ms == 37454
            assert [
                (gap.start_ms, gap.end_ms, gap.reason)
                for gap in coverage.gaps
                if gap.reason == "ASR_MISSING"
            ] == []
    finally:
        await database.dispose()


def test_verified_audio_clock_does_not_hide_missing_text_or_change_percentages() -> None:
    asyncio.run(_verify_audio_clock())


async def _verify_audio_clock() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        session = await seed_ended(database, ((0, 1000, "样本原文"),))
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            run = await db.scalar(select(RecordingRun).where(RecordingRun.session_id == session))
            assert live
            assert run
            audio = await db.scalar(select(MediaSegment).where(MediaSegment.run_id == run.id))
            assert audio
            audio.source_pts = {**audio.source_pts, "audio_packet_end": "107/40"}
            digest = "e" * 64
            info = {
                "start_ms": 0,
                "last_end_ms": 1257,
                "continuous": True,
                "synthetic": False,
                "stop_reason": "OFFLINE",
                "media_gap_validation": "VERIFIED",
                "manifest": "manifest.json",
                "manifest_sha256": digest,
                "audio_dispatch_complete": True,
                "audio_dispatch_sha256": digest,
            }
            run.process_info = info
            key = uuid4().hex + uuid4().hex
            blob = MediaBlob(
                sha256=key,
                size_bytes=1000,
                relative_path=f"{key}.mkv",
                mime_type="video/x-matroska",
                state="ready",
                sealed_at=run.started_at,
            )
            db.add(blob)
            await db.flush()
            video = MediaArtifact(
                content_id=live.content_id,
                blob_id=blob.id,
                kind="video",
                part_no=1,
                duration_ms=1257,
                retention_class="seven_days",
            )
            db.add(video)
            await db.flush()
            db.add(
                MediaSegment(
                    run_id=run.id,
                    artifact_id=video.id,
                    track="video",
                    sequence_no=0,
                    start_ms=0,
                    end_ms=1257,
                    precision="PTS",
                )
            )
            await db.flush()
            original = await read_coverage(db, session)
            before = await read_progress(db, session, live.content_id)
            assert before.audio_gap_count == 1
            assert [g.reason for g in original.gaps] == ["CORRECTION_MISSING", "AUDIO_MISSING"]
            proof = {
                "manifest_sha256": digest,
                "video_dts": 126000,
                "audio_pts": 150750,
                "audio_end": 240750,
                "video_end": 239130,
                "samples": 16000,
                "pieces": 1,
            }
            run.process_info = {**info, "audio_boundary_v1": proof}
            await db.flush()
            after = await read_coverage(db, session, lock=True)
            now = await read_progress(db, session, live.content_id)
            assert after.audio_ms == 1000
            assert after.duration_ms == 1257
            assert (
                after.audio_bps == original.audio_bps == now.audio_bps == before.audio_bps == 7955
            )
            assert now.audio_gap_count == 0
            assert now.correction_gap_count == 1
            assert after.partial
            assert [g.reason for g in after.gaps] == ["CORRECTION_MISSING"]
            # 末包证据失效、跳过的批次、过期清单或其他缺口，都必须保守回到原判定。
            changes: list[dict[str, object]] = [
                {"audio_boundary_v1": {**proof, "audio_end": 239129}},
                {"audio_boundary_v1": {**proof, "samples": 15999}},
                {"audio_boundary_v1": {**proof, "pieces": 2}},
                {"audio_boundary_v1": {**proof, "manifest_sha256": "f" * 64}},
                {"audio_boundary_v1": {"invalid": True}},
                {"audio_dispatch_sha256": "f" * 64},
                {"audio_unverified_batches": [0]},
                {"media_validation_state": "PARTIAL"},
                {"media_gap_validation": "PENDING"},
                {"stop_reason": "MONITOR_DISABLED"},
            ]
            for change in changes:
                run.process_info = {**info, "audio_boundary_v1": proof, **change}
                await db.flush()
                assert await read_coverage(db, session) == original
                assert (await read_progress(db, session, live.content_id)).audio_gap_count == 1
    finally:
        await database.dispose()


def test_reading_coverage_excludes_stale_simulated_and_unverified_windows() -> None:
    asyncio.run(_reading_sources())


async def _reading_sources() -> None:
    from finintel.transcription.reading_layout import (
        SCHEMA_VERSION,
        WINDOW_SIZE,
        candidates,
        compile_selection,
        document_id,
        input_digest,
        system_selection,
    )
    from finintel.transcription.reading_layout_jobs import read_window

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        segments = tuple(
            (i * 1000, (i + 1) * 1000, "无标点" if i < WINDOW_SIZE else "第一句。第二句。")
            for i in range(5 * WINDOW_SIZE)
        )
        session = await seed_ended(database, segments)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            assert live
            content = live.content_id
            for w, mode in enumerate(("only", "fallback", "fake", "unknown", "stale")):
                snapshot = await read_window(db, content, 1, w)
                options = candidates(snapshot, w)
                doc = Document(id=document_id(content, 1, w), kind="transcript", content_id=content)
                db.add(doc)
                await db.flush()
                version = DocumentVersion(
                    document_id=doc.id,
                    revision=1,
                    origin="system" if mode in ("only", "fallback", "stale") else "ai",
                    schema_version=SCHEMA_VERSION,
                    input_hash="stale" if mode == "stale" else input_digest(snapshot),
                    payload={
                        "annotations": compile_selection(options, system_selection(options)),
                        "simulated": mode == "fake",
                        **(
                            {"boundary_after": str(uuid4())}
                            if mode != "only" and mode != "unknown"
                            else {}
                        ),
                    },
                )
                db.add(version)
                await db.flush()
                doc.current_version_id = version.id
            await db.flush()
            progress = await read_progress(db, session, content)
            assert progress.reading_bps == 4000
            assert progress.reading_model_bps == 0
            assert progress.reading_deterministic_bps == progress.reading_fallback_bps == 2000
    finally:
        await database.dispose()
