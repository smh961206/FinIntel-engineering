"""历史尾音只接受匹配当前原始登记的独立补记。"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4, uuid5

import pytest
from live_fixture import create_live
from sqlalchemy import select

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    Notification,
    RecordingGap,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.notice_archive import archive_signals
from finintel.notice_live import LiveAssessment
from finintel.notices import sync_notices
from finintel.recording.tail_note import SCHEMA, TailNote

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("frozen", [False, True])
def test_tail_resolution_requires_current_evidence(frozen: bool) -> None:
    asyncio.run(_exercise(frozen))


async def _exercise(frozen: bool) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, cid, sid = await create_live(database)
        rid = uuid4()
        key = f"audio-tail:{rid}"
        now = datetime.now(UTC)
        check = now + timedelta(minutes=2)
        digest = hashlib.sha256(rid.bytes).hexdigest()
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = now
            run = RecordingRun(
                id=rid,
                session_id=sid,
                run_no=1,
                fence=2,
                state="INTERRUPTED",
                started_at=live.detected_at,
                ended_at=now,
                process_info={
                    "synthetic": False,
                    "auto_identity": "fixture",
                    "manifest_sha256": digest,
                    "independent_video_recovery": {"after_end": {"event_id": 1}},
                    "recovered_video_end_ms": 10000,
                    **({"audio_review_v1": {"state": "FROZEN"}} if frozen else {}),
                },
            )
            db.add(run)
            await db.flush()
            hashes = {}
            for track, end in (("audio", 6800), ("video", 10000)):
                hashes[track] = hashlib.sha256((str(rid) + track).encode()).hexdigest()
                blob = MediaBlob(
                    sha256=hashes[track],
                    relative_path=f"{rid.hex}/{track}",
                    size_bytes=10,
                    mime_type=f"{track}/mp4",
                    state="ready",
                    sealed_at=now,
                )
                db.add(blob)
                await db.flush()
                artifact = MediaArtifact(
                    content_id=cid,
                    blob_id=blob.id,
                    kind=track,
                    part_no=1,
                    retention_class="seven_days",
                    duration_ms=end,
                )
                db.add(artifact)
                await db.flush()
                db.add(
                    MediaSegment(
                        run_id=rid,
                        artifact_id=artifact.id,
                        track=track,
                        sequence_no=0,
                        start_ms=0,
                        end_ms=end,
                        precision="exact",
                    )
                )
            await db.flush()
            assessment = LiveAssessment()
            signals = [s for s in await archive_signals(db, check, assessment) if s.key == key]
            assert len(signals) == 1
            await sync_notices(db, signals, check, prefix=key)
            notice = (
                await db.scalars(select(Notification).where(Notification.incident_key == key))
            ).one()
            assert notice.resolved_at is None

            note = TailNote(
                session_id=sid,
                run_id=rid,
                fence=2,
                manifest=digest,
                audio_hash=hashes["audio"],
                video_hash=hashes["video"],
                wave_hash="e" * 64,
                seq=1,
                packets=128,
                offset=0,
                start_ms=6800,
                end_ms=9850,
                video_end_ms=10000,
            )
            doc = Document(id=uuid5(rid, SCHEMA), content_id=cid, kind="note")
            db.add(doc)
            await db.flush()
            body = "合成核听原文"
            revision = 0

            async def append(payload: TailNote | None, text: str = body) -> None:
                nonlocal revision
                revision += 1
                version = DocumentVersion(
                    document_id=doc.id,
                    revision=revision,
                    origin="ai",
                    body=text,
                    payload=payload.model_dump(mode="json") if payload else {},
                    schema_version=SCHEMA,
                    input_hash=(payload or note).digest(body),
                )
                db.add(version)
                await db.flush()
                doc.current_version_id = version.id
                await db.flush()

            async def unresolved() -> None:
                await db.flush()
                state = LiveAssessment()
                results = await archive_signals(db, check, state)
                assert any(s.key == key for s in results)
                assert key not in state.resolutions

            await append(note, "改动过的原文")
            await unresolved()
            for change in (
                {"session_id": uuid4()},
                {"fence": 3},
                {"manifest": "f" * 64},
                {"video_hash": "a" * 64},
                {"audio_hash": "a" * 64},
                {"end_ms": 9000},
                {"start_ms": 6700},
                {"seq": 2},
                {"video_end_ms": 10100},
            ):
                await append(note.model_copy(update=change))
                await unresolved()
            await append(None)
            await unresolved()
            await append(note)
            savepoint = await db.begin_nested()
            db.add(
                RecordingGap(
                    session_id=sid, start_ms=8500, end_ms=9100, reason="fixture", precision="exact"
                )
            )
            await unresolved()
            await savepoint.rollback()
            # 在接头之前结束的缺口不影响本次核听，也不会被补记消除。
            db.add(
                RecordingGap(
                    session_id=sid, start_ms=6000, end_ms=6800, reason="fixture", precision="exact"
                )
            )
            await db.flush()
            verified = LiveAssessment()
            assert not [s for s in await archive_signals(db, check, verified) if s.key == key]
            resolved = verified.resolutions[key]
            assert "150 毫秒未核实" in resolved
            assert body not in resolved
            await sync_notices(
                db, [], check + timedelta(seconds=1), prefix=key, resolutions=verified.resolutions
            )
            assert notice.resolution == resolved
            assert notice.read_at is None
            assert live.state == "CLOSED"
            assert run.state == "INTERRUPTED"
            assert run.process_info.get("audio_review_v1") == (
                {"state": "FROZEN"} if frozen else None
            )
    finally:
        await database.dispose()
