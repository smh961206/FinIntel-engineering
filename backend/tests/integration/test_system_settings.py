"""只在隔离 PG17 中验证系统设置的会话边界、统计口径和脱敏。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from live_fixture import create_live

from finintel.auth.models import SessionRecord
from finintel.config.models import (
    AccessConfig,
    BackupConfig,
    DeploymentSettings,
    EffectiveSettings,
    MediaConfig,
)
from finintel.db.models import (
    AuditLog,
    AuthSession,
    BackupRun,
    LocalSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.notice_storage import GIB, Space
from finintel.system_api import build_system_router

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_system_settings(tmp_path: Path) -> None:
    asyncio.run(check_settings(tmp_path))


async def check_settings(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    settings = Mock(
        spec=EffectiveSettings,
        deployment=Mock(spec=DeploymentSettings, media_dir=root),
        access=AccessConfig(),
        defaults=Mock(media=MediaConfig(retention_days=6), backup=BackupConfig(weekly_keep=5)),
        queues=Mock(
            limits=Mock(
                recordings=4,
                asr_per_session=2,
                timeline_per_session=1,
                retry_max_attempts=0,
                heartbeat_seconds=5,
                lease_timeout_seconds=30,
            )
        ),
    )
    now = datetime.now(UTC)
    earlier, later = now - timedelta(minutes=30), now + timedelta(minutes=30)
    current = SessionRecord(
        uuid4(), "local", b"fixture", b"csrf", True, False, earlier, now, later, later
    )

    async def require_session(request: Request) -> None:
        if not request.headers.get("x-fixture"):
            raise HTTPException(401)
        request.state.session_record = current

    app = FastAPI()
    app.include_router(build_system_router(database, settings, require_session))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture/system/"
        ) as client:
            for path in ("overview", "access", "platform-history?platform=douyin"):
                assert (await client.get(path)).status_code == 401
            client.headers["x-fixture"] = "1"
            with patch("finintel.notice_storage._sample", return_value=None):
                empty = (await client.get("overview")).json()
            assert empty["limits"] == dict(
                recordings=4,
                asr_per_session=2,
                timeline_per_session=1,
                retry_max_attempts=0,
                heartbeat_seconds=5,
                lease_timeout_seconds=30,
                retention_days=6,
                asr_temp_hours=24,
                keep_images=True,
                keep_text=True,
                protect_pending=True,
                daily_keep=7,
                weekly_keep=5,
                include_av=False,
                rpo_hours_target=24,
                rto_hours_target=2,
            )
            assert empty["space"] is None
            assert empty["backup"] is None
            assert empty["media"] is None
            _, content, _ = await create_live(database)
            blob, other = uuid4(), uuid4()
            async with database.session_factory.begin() as db:
                for index, (key, size, state, mime) in enumerate(
                    [
                        (blob, 100, "ready", "video/mp4"),
                        (other, 40, "ready", "audio/mpeg"),
                        (uuid4(), 500, "missing", "video/mp4"),
                    ]
                ):
                    db.add(
                        MediaBlob(
                            id=key,
                            relative_path="private/" + str(key),
                            sha256=str(index) * 64,
                            state=state,
                            size_bytes=size,
                            mime_type=mime,
                            sealed_at=now,
                        )
                    )
                await db.flush()
                refs = [
                    MediaArtifact(
                        content_id=content,
                        blob_id=key,
                        kind="fixture",
                        retention_class="seven_days",
                    )
                    for key in (blob, blob, other)
                ]
                db.add_all(refs)
                await db.flush()
                for index, ref in enumerate(refs):
                    db.add(
                        MediaHold(
                            artifact_id=ref.id,
                            reason="private",
                            released_at=now if index == 2 else None,
                        )
                    )
                db.add_all(
                    [
                        BackupRun(
                            kind="backup",
                            state="SUCCEEDED",
                            created_at=earlier,
                            finished_at=earlier,
                        ),
                        BackupRun(
                            kind="backup",
                            state="failed",
                            created_at=now,
                            manifest={"key": "private"},
                        ),
                        BackupRun(kind="restore", state="private", created_at=now),
                        AuditLog(
                            operation="external_services.runtime_published",
                            actor="private",
                            created_at=later,
                            changes={"secret": "private"},
                        ),
                        AuditLog(operation="private", actor="private", created_at=later),
                        AuthSession(
                            platform="bilibili",
                            state="pending",
                            expires_at=earlier,
                            error_code="private",
                        ),
                        AuthSession(platform="douyin", state="confirmed", expires_at=later),
                    ]
                )
                for mode in ("current", "active", "revoked", "expired", "anonymous"):
                    db.add(
                        LocalSession(
                            id=current.id if mode == "current" else uuid4(),
                            token_key_id="private",
                            token_hash=uuid4().bytes,
                            csrf_hash=uuid4().bytes,
                            authenticated=mode != "anonymous",
                            last_seen_at=now,
                            idle_expires_at=earlier if mode == "expired" else later,
                            absolute_expires_at=later,
                            revoked_at=now if mode == "revoked" else None,
                        )
                    )

            with patch(
                "finintel.notice_storage._sample", return_value=Space(20 * GIB, 15 * GIB, 5 * GIB)
            ):
                result = await client.get("overview?include_media=true")
            assert "private" not in result.text
            detail = result.json()
            assert detail["space"]["pressure"] == "critical"
            assert detail["media"] == dict(
                total=140, video=100, audio=40, image=0, other=0, held=100
            )
            assert detail["changes"][0]["operation"] == "external_services.runtime_published"
            assert detail["backup"]["state"] == "failed"
            assert detail["backup"]["local_database_verified_at"] is None
            assert detail["last_backup_at"]
            assert detail["restore"]["state"] == "unknown"
            verified = datetime.now(UTC)
            async with database.session_factory.begin() as db:
                db.add(
                    BackupRun(
                        kind="backup",
                        state="succeeded",
                        created_at=verified,
                        finished_at=verified,
                        manifest={
                            "type": "manual_local_database",
                            "off_device": False,
                            "include_av": False,
                            "verification": "isolated_pg17_logical",
                            "restore_checked_at": verified.isoformat(),
                            "path": "private",
                        },
                    )
                )
            check = await client.get("overview")
            assert "private" not in check.text
            assert check.json()["backup"]["local_database_verified_at"] is not None
            access = await client.get("access")
            assert str(current.id) not in access.text
            assert "private" not in access.text
            assert access.json()["other_sessions"] == len(access.json()["recent_activity"]) == 1
            for platform, state in (("bilibili", "expired"), ("douyin", "confirmed")):
                records = await client.get("platform-history", params={"platform": platform})
                assert "private" not in records.text
                (scan,) = records.json()["items"]
                assert scan["state"] == state
                assert set(scan) == {"state", "created_at"}
            assert (await client.get("platform-history?platform=invalid")).status_code == 422
    finally:
        await database.dispose()
