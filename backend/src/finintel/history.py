"""工作台历史可见性，原业务对象和关联证据始终保留。"""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Text, cast, literal, select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import AuditLog, LiveSession, RecordingRun, ResourceRevision, Setting, Task
from finintel.db.session import Database
from finintel.runtime.states import is_terminal_task_state

type Kind = Literal["task", "live"]


def _prefix(kind: Kind) -> str:
    return f"history.deleted.{kind}."


def visible(kind: Kind, identifier: InstrumentedAttribute[UUID]) -> ColumnElement[bool]:
    key = literal(_prefix(kind)) + cast(identifier, Text)
    return ~select(Setting.id).where(Setting.key == key).exists()


async def delete_record(database: Database, kind: Kind, identifier: UUID, match: str) -> None:
    key = _prefix(kind) + str(identifier)
    async with database.session() as db, db.begin():
        if kind == "task":
            task = await db.get(Task, identifier, with_for_update=True)
            if task is None:
                raise HTTPException(404, "任务不存在")
            revision = task.revision
            eligible = is_terminal_task_state(task.state)
        else:
            live = await db.get(LiveSession, identifier, with_for_update=True)
            if live is None:
                raise HTTPException(404, "直播不存在")
            version = await db.get(
                ResourceRevision, ("live_session", str(identifier)), with_for_update=True
            )
            revision = version.revision if version else 0
            active = await db.scalar(
                select(RecordingRun.id)
                .where(
                    RecordingRun.session_id == identifier,
                    RecordingRun.state.in_(("STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPING")),
                )
                .limit(1)
            )
            eligible = live.state == "CLOSED" and active is None
        if await db.scalar(select(Setting.id).where(Setting.key == key)):
            return
        if match != f'"{kind}-revision-{revision}"':
            raise HTTPException(412, "记录已变化，请重新查看后确认")
        if not eligible:
            raise HTTPException(409, "记录尚未结束，无法删除")
        db.add(Setting(key=key, value={"revision": revision}))
        db.add(
            AuditLog(
                actor="local",
                operation=f"delete_{kind}_record",
                object_id=identifier,
                changes={"revision": revision},
            )
        )
