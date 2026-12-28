"""单用户工作台按场次同步时间引用。不改录制行、原片或保留时间。"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, Setting
from finintel.db.session import Database
from finintel.history import visible

type Millis = Annotated[int, Field(strict=True, ge=0, le=9007199254740991)]


class LiveBookmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ms: Millis
    note: str = Field(max_length=500)


class LiveBookmarkChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["add", "remove", "note", "merge"]
    times: list[Millis] = Field(min_length=1, max_length=1000)
    note: str = Field(max_length=500)

    @model_validator(mode="after")
    def validate_action(self) -> "LiveBookmarkChange":
        if self.action != "merge" and len(self.times) != 1:
            raise ValueError("一次只能编辑一个重点")
        if (self.action != "note" and self.note) or "\x00" in self.note:
            raise ValueError("备注格式不正确")
        return self


class LiveBookmarks(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    items: list[LiveBookmark]

    def etag(self) -> str:
        return f'"bookmarks-{self.revision}"'


class _Stored(LiveBookmarks):
    # 老设备可能晚于其他设备的删除操作首次上线。仅保留删除秒数，不保留备注。
    removed: list[int]

    def apply(self, change: LiveBookmarkChange, match: str) -> "_Stored":
        if match != self.etag():
            raise HTTPException(412, "本场收藏已更新，请刷新后再操作")
        by_second = {item.ms // 1000: item for item in self.items}
        removed = set(self.removed)
        for ms in change.times:
            second = ms // 1000
            previous = by_second.get(second)
            if change.action in ("note", "remove"):
                if not previous or previous.ms != ms:
                    raise HTTPException(409, "重点位置已变化")
                if change.action == "remove":
                    del by_second[second]
                    removed.add(second)
                else:
                    by_second[second] = LiveBookmark(ms=ms, note=change.note.strip())
            elif not previous and (change.action == "add" or second not in removed):
                by_second[second] = LiveBookmark(ms=ms, note="")
                removed.discard(second)
        items = sorted(by_second.values(), key=lambda item: item.ms)
        if items == self.items:
            return self
        return _Stored(revision=self.revision + 1, items=items, removed=sorted(removed))


async def _row(db: AsyncSession, session_id: UUID, *, writing: bool) -> Setting | None:
    if not await db.scalar(
        select(LiveSession.id).where(LiveSession.id == session_id, visible("live", LiveSession.id))
    ):
        raise HTTPException(404, "直播会话不存在")
    key = f"reading.bookmarks.v1.{session_id}"
    query = select(Setting).where(Setting.key == key)
    if writing:
        # 首次并发创建也只允许一个写者，不锁定直播会话与租约。
        await db.execute(
            insert(Setting)
            .values(key=key, value=_empty().model_dump())
            .on_conflict_do_nothing(index_elements=[Setting.key])
        )
        query = query.with_for_update()
    return await db.scalar(query)


def _empty() -> _Stored:
    return _Stored(revision=0, items=[], removed=[])


def _reply(response: Response, data: _Stored) -> LiveBookmarks:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["ETag"] = data.etag()
    return LiveBookmarks(revision=data.revision, items=data.items)


def build_bookmark_router(
    database: Database,
    require_session: Callable[..., Awaitable[Any]],
    require_csrf: Callable[..., Awaitable[Any]],
) -> APIRouter:
    router = APIRouter(tags=["live"], dependencies=[Depends(require_session)])
    path = "/live-sessions/{session_id}/bookmarks"

    @router.get(path, operation_id="listLiveBookmarks")
    async def read(session_id: UUID, response: Response) -> LiveBookmarks:
        async with database.session() as db:
            row = await _row(db, session_id, writing=False)
            return _reply(response, _Stored.model_validate(row.value) if row else _empty())

    @router.put(path, operation_id="updateLiveBookmarks", dependencies=[Depends(require_csrf)])
    async def update(
        session_id: UUID,
        change: LiveBookmarkChange,
        response: Response,
        match: Annotated[str, Header(alias="If-Match")],
    ) -> LiveBookmarks:
        async with database.session_factory.begin() as db:
            row = await _row(db, session_id, writing=True)
            if row is None:
                raise HTTPException(503, "暂时无法保存收藏")
            previous = _Stored.model_validate(row.value)
            current = previous.apply(change, match)
            if current is not previous:
                row.value = current.model_dump()
                row.updated_at = func.clock_timestamp()
            return _reply(response, current)

    return router
