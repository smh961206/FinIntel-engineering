"""Shared startup checks between recover, API and background processes."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from finintel.db.models import EventCursor, Setting
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.config import RuntimeConfig, load_runtime_config

RECOVERY_MARKER_KEY = "runtime.recovery"
RECOVERY_MARKER_VERSION = "1"


@dataclass(frozen=True, slots=True)
class RecoveryMarker:
    schema_revision: str
    business_tables: int
    event_epoch: uuid.UUID
    event_cursor: int
    completed_at: str


def runtime_config_from_environment() -> RuntimeConfig:
    configured = os.environ.get("FININTEL_CONFIG_DIR")
    if configured is None:
        return load_runtime_config()
    config_dir = Path(configured)
    return load_runtime_config(config_dir.parent)


async def write_recovery_marker(
    database: Database,
    *,
    schema_revision: str,
    business_tables: int,
) -> RecoveryMarker:
    async with UnitOfWork(database.session_factory) as uow:
        cursor = await uow.session.scalar(
            select(EventCursor).where(EventCursor.singleton.is_(True))
        )
        if cursor is None:
            raise RuntimeError("event cursor singleton is missing")
        completed_at = datetime.now(UTC).isoformat()
        marker = RecoveryMarker(
            schema_revision=schema_revision,
            business_tables=business_tables,
            event_epoch=cursor.epoch,
            event_cursor=cursor.last_id,
            completed_at=completed_at,
        )
        payload: dict[str, object] = {
            "version": RECOVERY_MARKER_VERSION,
            "schema_revision": marker.schema_revision,
            "business_tables": marker.business_tables,
            "event_epoch": str(marker.event_epoch),
            "event_cursor": marker.event_cursor,
            "completed_at": marker.completed_at,
        }
        row = await uow.session.scalar(
            select(Setting).where(Setting.key == RECOVERY_MARKER_KEY).with_for_update()
        )
        if row is None:
            row = Setting(key=RECOVERY_MARKER_KEY, value=payload)
            uow.session.add(row)
        else:
            row.value = payload
            row.updated_at = datetime.now(UTC)
        await uow.commit()
        return marker


async def require_recovery_marker(
    database: Database,
    *,
    schema_revision: str,
    business_tables: int,
) -> RecoveryMarker:
    async with UnitOfWork(database.session_factory) as uow:
        cursor = await uow.session.scalar(
            select(EventCursor).where(EventCursor.singleton.is_(True))
        )
        row = await uow.session.scalar(select(Setting).where(Setting.key == RECOVERY_MARKER_KEY))
        await uow.commit()
    if cursor is None:
        raise RuntimeError("event cursor singleton is missing")
    if row is None:
        raise RuntimeError("runtime recovery marker is missing")
    value = row.value
    if value.get("version") != RECOVERY_MARKER_VERSION:
        raise RuntimeError("runtime recovery marker version is unsupported")
    if value.get("schema_revision") != schema_revision:
        raise RuntimeError("runtime recovery schema revision mismatch")
    if value.get("business_tables") != business_tables:
        raise RuntimeError("runtime recovery table count mismatch")
    marker_epoch_raw = value.get("event_epoch")
    try:
        marker_epoch = uuid.UUID(str(marker_epoch_raw))
    except (ValueError, TypeError) as error:
        raise RuntimeError("runtime recovery event epoch is invalid") from error
    if marker_epoch != cursor.epoch:
        raise RuntimeError("runtime recovery event epoch is stale")
    return RecoveryMarker(
        schema_revision=str(value["schema_revision"]),
        business_tables=int(value["business_tables"]),
        event_epoch=marker_epoch,
        event_cursor=int(value.get("event_cursor", 0)),
        completed_at=str(value.get("completed_at", "")),
    )


__all__ = [
    "RECOVERY_MARKER_KEY",
    "RECOVERY_MARKER_VERSION",
    "RecoveryMarker",
    "require_recovery_marker",
    "runtime_config_from_environment",
    "write_recovery_marker",
]
